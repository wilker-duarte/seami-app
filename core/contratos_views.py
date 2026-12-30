import io
import json
import os
import re
import zipfile
from decimal import Decimal, InvalidOperation
from datetime import datetime, date
from django.shortcuts import render, redirect, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.views.decorators.http import require_POST
from django.http import JsonResponse, HttpResponse
from django.utils import timezone
from django.db import transaction
from django.db.models import Q

from accounts.permissions import gestao_contratual_required
from presencas.models import (
    Contrato, StatusContrato,
    FaturaContrato, StatusFaturaContrato,
    AnexoContrato,
    EmpenhoContrato, TipoEmpenhoContrato, StatusEmpenhoContrato,
    Orgao, StatusRecebimentoAcordo, Aluno,
)

MONTH_ABBREV_PT = ['', 'Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun', 'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez']
MONTH_MAP_PT = {
    'jan': 1, 'janeiro': 1,
    'fev': 2, 'fevereiro': 2,
    'mar': 3, 'marco': 3, 'março': 3,
    'abr': 4, 'abril': 4,
    'mai': 5, 'maio': 5,
    'jun': 6, 'junho': 6,
    'jul': 7, 'julho': 7,
    'ago': 8, 'agosto': 8,
    'set': 9, 'setembro': 9,
    'out': 10, 'outubro': 10,
    'nov': 11, 'novembro': 11,
    'dez': 12, 'dezembro': 12,
}


def parse_competencia_ym(val):
    """Normaliza competências ('12/2026', '2026-12', 'Dez/2026', 'Dezembro/2026') para 'YYYY-MM'."""
    if not val:
        return ''
    s = str(val).strip()
    m1 = re.match(r'^(\d{4})[-/](\d{1,2})$', s)
    if m1:
        y, m = int(m1.group(1)), int(m1.group(2))
        if 1 <= m <= 12:
            return f"{y:04d}-{m:02d}"
    m2 = re.match(r'^(\d{1,2})[-/](\d{4})$', s)
    if m2:
        m, y = int(m2.group(1)), int(m2.group(2))
        if 1 <= m <= 12:
            return f"{y:04d}-{m:02d}"
    m3 = re.match(r'^([a-zA-ZçÇ]+)\s*[-/]\s*(\d{4})$', s)
    if m3:
        m_num = MONTH_MAP_PT.get(m3.group(1).lower())
        y = int(m3.group(2))
        if m_num:
            return f"{y:04d}-{m_num:02d}"
    return ''


def format_competencia_br(ym):
    """Converte 'YYYY-MM' em ('MM/YYYY', 'Dez/2026')."""
    if not ym or '-' not in ym:
        return (ym or '-', ym or '-')
    try:
        y_s, m_s = ym.split('-')[:2]
        y, m = int(y_s), int(m_s)
        if 1 <= m <= 12:
            return (f"{m:02d}/{y}", f"{MONTH_ABBREV_PT[m]}/{y}")
    except ValueError:
        pass
    return (ym, ym)


def iter_ym_range(start_ym, end_ym, max_months=132):
    """Gera lista ordenada de strings 'YYYY-MM' de start_ym até end_ym (inclusive)."""
    if not start_ym or not end_ym or '-' not in start_ym or '-' not in end_ym:
        return []
    try:
        sy, sm = map(int, start_ym.split('-')[:2])
        ey, em = map(int, end_ym.split('-')[:2])
    except ValueError:
        return []
    if (sy, sm) > (ey, em):
        sy, sm, ey, em = ey, em, sy, sm
    out = []
    cy, cm = sy, sm
    while (cy, cm) <= (ey, em) and len(out) < max_months:
        out.append(f"{cy:04d}-{cm:02d}")
        cm += 1
        if cm > 12:
            cm = 1
            cy += 1
    return out


def normalizar_empenhos_fatura(fat):
    """
    Retorna lista padronizada dos empenhos vinculados a uma fatura (suporta
    1 nota vinculada a 2 ou mais empenhos, com valor rateado opcional).
    """
    raw = getattr(fat, 'empenhos_vinculados', None)
    itens = []
    if isinstance(raw, list) and len(raw) > 0:
        for item in raw:
            if not isinstance(item, dict):
                continue
            num = str(item.get('numero_empenho') or '').strip()
            if not num:
                continue
            val_raw = item.get('valor')
            val_dec = None
            if val_raw not in (None, ''):
                d_tmp = parse_decimal_brl(val_raw, default=Decimal('0.00'))
                if d_tmp > 0:
                    val_dec = d_tmp
            itens.append({
                'numero_empenho': num,
                'valor': float(val_dec) if val_dec is not None else None,
                'valor_fmt': format_brl(val_dec) if val_dec is not None else '',
                'valor_raw': format_brl_num(val_dec) if val_dec is not None else '',
            })
    if not itens and getattr(fat, 'numero_empenho', ''):
        partes = [p.strip() for p in re.split(r'[+,;]+', fat.numero_empenho) if p.strip()]
        for num in partes:
            itens.append({
                'numero_empenho': num,
                'valor': None,
                'valor_fmt': '',
                'valor_raw': '',
            })
    return itens


def parse_filtro_periodo_contratos(request, today, anos_disponiveis=None, fallback_primeiro_ano=False):
    """
    Analisa os parâmetros GET de filtro temporal do Módulo VI (Gestão Contratual):
      - modo_periodo: 'ano' (padrão: ano atual), 'personalizado' (YYYY-MM a YYYY-MM) ou 'tudo' (toda a vigência)
      - ano: inteiro (padrão: today.year)
      - periodo_inicio / periodo_fim: 'YYYY-MM'
    Retorna dicionário padronizado com ym_inicio, ym_fim, rótulos e query_string para preservar navegação.
    """
    anos_int = sorted({int(a) for a in (anos_disponiveis or []) if str(a).isdigit()})
    modo_raw = (request.GET.get('modo_periodo') or '').strip().lower()
    p_ini_raw = (request.GET.get('periodo_inicio') or '').strip()
    p_fim_raw = (request.GET.get('periodo_fim') or '').strip()
    ano_raw = (request.GET.get('ano') or '').strip()

    if modo_raw not in ('ano', 'personalizado', 'tudo'):
        if p_ini_raw or p_fim_raw:
            modo = 'personalizado'
        else:
            modo = 'ano'
    else:
        modo = modo_raw

    if ano_raw.isdigit():
        ano_sel = int(ano_raw)
    else:
        if fallback_primeiro_ano and anos_int and today.year not in anos_int:
            # Escolhe o ano mais próximo do ano atual dentro da vigência do contrato
            ano_sel = min(anos_int, key=lambda y: abs(y - today.year))
        else:
            ano_sel = today.year

    if modo == 'personalizado':
        ym_ini = parse_competencia_ym(p_ini_raw) or f"{ano_sel:04d}-01"
        ym_fim = parse_competencia_ym(p_fim_raw) or f"{ano_sel:04d}-12"
        if ym_ini > ym_fim:
            ym_ini, ym_fim = ym_fim, ym_ini
        ini_mm, ini_ab = format_competencia_br(ym_ini)
        fim_mm, fim_ab = format_competencia_br(ym_fim)
        periodo_label = f"{ini_ab} a {fim_ab}" if ym_ini != ym_fim else ini_ab
        periodo_curto = f"{ini_mm}–{fim_mm}" if ym_ini != ym_fim else ini_mm
        qs = f"modo_periodo=personalizado&periodo_inicio={ym_ini}&periodo_fim={ym_fim}"
    elif modo == 'tudo':
        ym_ini = None
        ym_fim = None
        periodo_label = 'Toda a Vigência'
        periodo_curto = 'Vigência Total'
        qs = 'modo_periodo=tudo'
    else:
        ym_ini = f"{ano_sel:04d}-01"
        ym_fim = f"{ano_sel:04d}-12"
        periodo_label = f"Ano {ano_sel}"
        periodo_curto = str(ano_sel)
        qs = f"modo_periodo=ano&ano={ano_sel}"

    return {
        'modo_periodo': modo,
        'ano_selecionado': ano_sel,
        'periodo_inicio': ym_ini or f"{ano_sel:04d}-01",
        'periodo_fim': ym_fim or f"{ano_sel:04d}-12",
        'ym_inicio': ym_ini,
        'ym_fim': ym_fim,
        'periodo_label': periodo_label,
        'periodo_curto': periodo_curto,
        'query_string': qs,
        'is_filtrado': bool(ym_ini or ym_fim),
    }


def _normalizar_competencias_encerradas(contrato):
    """Retorna conjunto de chaves normalizadas ('YYYY-MM' ou raw) das competências finalizadas manualmente."""
    raw_list = getattr(contrato, 'competencias_encerradas', None) or []
    res = set()
    if isinstance(raw_list, list):
        for item in raw_list:
            s = str(item or '').strip()
            if not s:
                continue
            ym = parse_competencia_ym(s)
            res.add(ym or s.lower())
    return res


def calcular_resumo_financeiro_contrato(contrato, today=None, ym_inicio=None, ym_fim=None):
    """
    Calcula a visão completa de empenhos, cronograma mensal até o final do contrato,
    identificação de meses pagos (antes ou depois do mês atual), alertas de empenhos
    do mês não pago e totais ('quanto já foi' vs 'quanto falta para finalizar').
    Quando ym_inicio / ym_fim são informados (ex.: ano atual ou período personalizado),
    todos os indicadores de execução, cards e contagens de meses refletem exclusivamente
    o período filtrado (ex.: 5/12 em 2026 e 0/3 em 2027), preservando os totais globais
    em *_global para referência e validações.
    """
    if today is None:
        today = timezone.localdate()
    atual_ym = f"{today.year:04d}-{today.month:02d}"

    empenhos_objs = list(contrato.empenhos.all().order_by('competencia_inicio', 'id'))
    faturas_objs = list(contrato.faturas.all().order_by('-data_emissao', '-id'))
    comp_encerradas = _normalizar_competencias_encerradas(contrato)

    # 1. Determina todos os meses da vigência até o final do contrato (suporta até 10+ anos)
    if contrato.data_inicio and contrato.data_fim:
        start_ym = f"{contrato.data_inicio.year:04d}-{contrato.data_inicio.month:02d}"
        end_ym = f"{contrato.data_fim.year:04d}-{contrato.data_fim.month:02d}"
        meses_set = set(iter_ym_range(start_ym, end_ym, max_months=132))
    elif contrato.data_inicio:
        start_ym = f"{contrato.data_inicio.year:04d}-{contrato.data_inicio.month:02d}"
        end_y = contrato.data_inicio.year + (1 if contrato.data_inicio.month > 1 else 0)
        end_m = contrato.data_inicio.month - 1 if contrato.data_inicio.month > 1 else 12
        meses_set = set(iter_ym_range(start_ym, f"{end_y:04d}-{end_m:02d}", max_months=24))
    else:
        meses_set = set(iter_ym_range(f"{today.year:04d}-01", f"{today.year:04d}-12", max_months=12))

    # Garante inclusão de quaisquer meses referenciados em empenhos ou faturas
    for emp in empenhos_objs:
        ci = parse_competencia_ym(emp.competencia_inicio)
        cf = parse_competencia_ym(emp.competencia_fim) or ci
        if ci:
            for ym in iter_ym_range(ci, cf, max_months=132):
                meses_set.add(ym)
    for fat in faturas_objs:
        ym_f = parse_competencia_ym(fat.competencia)
        if ym_f:
            meses_set.add(ym_f)

    meses_ordenados = sorted(meses_set)
    total_meses = len(meses_ordenados)

    valor_mensal_ref = Decimal(contrato.valor_mensal or 0)
    if valor_mensal_ref <= 0 and contrato.valor_anual and contrato.valor_anual > 0:
        valor_mensal_ref = (Decimal(contrato.valor_anual) / Decimal('12')).quantize(Decimal('0.01'))

    valor_total_contrato = (
        (valor_mensal_ref * Decimal(total_meses)).quantize(Decimal('0.01'))
        if (valor_mensal_ref > 0 and total_meses > 0)
        else Decimal(contrato.valor_anual or 0)
    )

    # 2. Mapeia empenhos e faturas por mês
    empenhos_por_mes = {ym: [] for ym in meses_ordenados}
    faturas_por_mes = {ym: [] for ym in meses_ordenados}

    for fat in faturas_objs:
        ym_f = parse_competencia_ym(fat.competencia)
        if ym_f in faturas_por_mes:
            faturas_por_mes[ym_f].append(fat)

    empenhos_list = []
    total_empenhado = Decimal('0.00')
    total_liquidado_empenhos = Decimal('0.00')

    # Mapeia dinamicamente quanto já foi utilizado (faturas PAGAS) e quanto há lançado em aberto por nº de empenho
    consumido_por_empenho = {}
    qtd_faturas_pagas_emp = {}
    pendente_por_empenho = {}
    for fat in faturas_objs:
        v_f = Decimal(fat.valor or 0)
        vincs = normalizar_empenhos_fatura(fat)
        if not vincs or v_f <= 0:
            continue
        is_paga = (fat.status == StatusFaturaContrato.PAGA)
        target_map = consumido_por_empenho if is_paga else pendente_por_empenho
        soma_expl = sum((Decimal(str(x['valor'])) for x in vincs if x.get('valor')), Decimal('0.00'))
        if soma_expl > 0:
            for x in vincs:
                k = x['numero_empenho'].strip().upper()
                if x.get('valor'):
                    val_add = Decimal(str(x['valor'])).quantize(Decimal('0.01'))
                    target_map[k] = target_map.get(k, Decimal('0.00')) + val_add
                    if is_paga:
                        qtd_faturas_pagas_emp[k] = qtd_faturas_pagas_emp.get(k, 0) + 1
        else:
            n_v = len(vincs)
            parte_base = (v_f / Decimal(n_v)).quantize(Decimal('0.01'))
            acum_v = Decimal('0.00')
            for idx_v, x in enumerate(vincs):
                k = x['numero_empenho'].strip().upper()
                val_add = (v_f - acum_v) if idx_v == (n_v - 1) else parte_base
                acum_v += val_add
                target_map[k] = target_map.get(k, Decimal('0.00')) + val_add
                if is_paga:
                    qtd_faturas_pagas_emp[k] = qtd_faturas_pagas_emp.get(k, 0) + 1

    # Agrupa ocorrências por nº de empenho para alocar FIFO caso haja múltiplos lançamentos com o mesmo número
    contagem_por_num_emp = {}
    for emp in empenhos_objs:
        k_n = (emp.numero_empenho or '').strip().upper()
        contagem_por_num_emp[k_n] = contagem_por_num_emp.get(k_n, 0) + 1
    saldo_alocar_pago = dict(consumido_por_empenho)
    saldo_alocar_pend = dict(pendente_por_empenho)
    idx_alocado_num = {}

    for emp in empenhos_objs:
        v_emp = Decimal(emp.valor_empenhado or 0)
        k_emp = (emp.numero_empenho or '').strip().upper()
        idx_alocado_num[k_emp] = idx_alocado_num.get(k_emp, 0) + 1
        is_ultimo_mesmo_num = (idx_alocado_num[k_emp] >= contagem_por_num_emp.get(k_emp, 1))

        disp_pago = saldo_alocar_pago.get(k_emp, Decimal('0.00'))
        if is_ultimo_mesmo_num:
            v_liq = disp_pago
            saldo_alocar_pago[k_emp] = Decimal('0.00')
        else:
            v_liq = min(v_emp, disp_pago)
            saldo_alocar_pago[k_emp] = max(Decimal('0.00'), disp_pago - v_liq)

        disp_pend = saldo_alocar_pend.get(k_emp, Decimal('0.00'))
        if is_ultimo_mesmo_num:
            v_pend_fat = disp_pend
            saldo_alocar_pend[k_emp] = Decimal('0.00')
        else:
            v_pend_fat = min(max(Decimal('0.00'), v_emp - v_liq), disp_pend)
            saldo_alocar_pend[k_emp] = max(Decimal('0.00'), disp_pend - v_pend_fat)

        v_rest = max(Decimal('0.00'), v_emp - v_liq)
        v_exced = max(Decimal('0.00'), v_liq - v_emp)
        pct_utilizado = (
            min(100.0, round(float((v_liq / v_emp) * Decimal('100')), 1))
            if v_emp > 0 else (100.0 if v_liq > 0 else 0.0)
        )

        # Situação 100% dinâmica calculada a partir das faturas pagas vinculadas ao empenho
        if v_emp > 0 and v_liq >= (v_emp * Decimal('0.99')):
            status_din = StatusEmpenhoContrato.PAGO
            status_din_display = 'Excedido' if v_exced > Decimal('0.01') else 'Pago / Utilizado (100%)'
        elif v_liq > 0:
            status_din = StatusEmpenhoContrato.PARCIAL
            status_din_display = f'Pago Parcial ({pct_utilizado}%)'
        else:
            status_din = StatusEmpenhoContrato.PENDENTE
            status_din_display = 'Em Aberto (0%)'

        total_empenhado += v_emp
        total_liquidado_empenhos += v_liq

        # Relação dinâmica do empenho com o valor total do contrato
        pct_do_contrato = (
            min(100.0, round(float((v_emp / valor_total_contrato) * Decimal('100')), 1))
            if valor_total_contrato > 0 else 100.0
        )
        is_cobertura_parcial = bool(valor_total_contrato > 0 and v_emp < (valor_total_contrato * Decimal('0.99')))
        cobertura_label = f"Parcial ({pct_do_contrato}% do contrato)" if is_cobertura_parcial else "Integral (100% do contrato)"
        qtd_nfs_pagas = qtd_faturas_pagas_emp.get(k_emp, 0)

        ci = parse_competencia_ym(emp.competencia_inicio)
        cf = parse_competencia_ym(emp.competencia_fim) or ci
        if emp.tipo == TipoEmpenhoContrato.ANUAL:
            if ci and cf and cf != ci:
                meses_cobertos = [m for m in iter_ym_range(ci, cf, max_months=132) if m in empenhos_por_mes]
            elif ci:
                # 12 meses a partir de ci dentro da vigência
                idx_start = meses_ordenados.index(ci) if ci in meses_ordenados else 0
                meses_cobertos = meses_ordenados[idx_start:idx_start + 12]
            else:
                meses_cobertos = list(meses_ordenados)
        else:
            meses_cobertos = [ci] if ci in empenhos_por_mes else []

        for ym in meses_cobertos:
            empenhos_por_mes[ym].append((emp, len(meses_cobertos)))

        ci_mm, ci_lbl = format_competencia_br(ci) if ci else ('Vigência Geral', 'Vigência Geral')
        cf_mm, cf_lbl = format_competencia_br(cf) if cf else ('', '')
        periodo_label = ci_lbl if (not cf or cf == ci) else f"{ci_lbl} a {cf_lbl}"

        # Alerta individual na lista de empenhos apenas para casos de excedência
        emp_alerta = bool(v_exced > Decimal('0.01'))
        emp_posicao = 'atual' if ci == atual_ym else ('anterior' if (ci and ci < atual_ym) else ('futuro' if ci else 'geral'))

        empenhos_list.append({
            'id': emp.id,
            'contrato_id': contrato.id,
            'numero_empenho': emp.numero_empenho,
            'numero_processo': emp.numero_processo or contrato.numero_processo_sei or '',
            'numero_processo_raw': emp.numero_processo or '',
            'tipo': emp.tipo,
            'tipo_display': emp.get_tipo_display(),
            'competencia_inicio': ci,
            'competencia_fim': cf,
            'periodo_label': periodo_label,
            'valor_empenhado': float(v_emp),
            'valor_empenhado_fmt': format_brl(v_emp),
            'valor_empenhado_raw': format_brl_num(v_emp),
            'valor_liquidado': float(v_liq),
            'valor_liquidado_fmt': format_brl(v_liq),
            'valor_liquidado_raw': format_brl_num(v_liq),
            'valor_restante': float(v_rest),
            'valor_restante_fmt': format_brl(v_rest),
            'valor_restante_raw': format_brl_num(v_rest),
            'valor_excedente': float(v_exced),
            'valor_excedente_fmt': format_brl(v_exced),
            'valor_pendente_faturas': float(v_pend_fat),
            'valor_pendente_faturas_fmt': format_brl(v_pend_fat),
            'pct_utilizado': pct_utilizado,
            'qtd_faturas_pagas': qtd_nfs_pagas,
            'pct_do_contrato': pct_do_contrato,
            'is_cobertura_parcial': is_cobertura_parcial,
            'cobertura_label': cobertura_label,
            'valor_consumido_faturas': float(v_liq),
            'valor_consumido_faturas_fmt': format_brl(v_liq),
            'status': status_din,
            'status_display': status_din_display,
            'data_empenho': emp.data_empenho.strftime('%d/%m/%Y') if emp.data_empenho else '',
            'data_empenho_iso': emp.data_empenho.isoformat() if emp.data_empenho else '',
            'data_pagamento': emp.data_pagamento.strftime('%d/%m/%Y') if emp.data_pagamento else '',
            'data_pagamento_iso': emp.data_pagamento.isoformat() if emp.data_pagamento else '',
            'observacao': emp.observacao or '',
            'em_alerta': emp_alerta,
            'posicao_temporal': emp_posicao,
        })

    # 3. Constrói cronograma mês a mês até o final do contrato
    cronograma_meses = []
    meses_pagos_count = 0
    meses_pagos_antes_count = 0
    meses_pagos_depois_count = 0
    meses_alerta = []
    soma_pago_cronograma = Decimal('0.00')
    tem_alerta_mes_atual = False
    mes_atual_pago = False

    for ym in meses_ordenados:
        mm_yyyy, abrev_lbl = format_competencia_br(ym)
        if ym < atual_ym:
            posicao = 'anterior'
        elif ym == atual_ym:
            posicao = 'atual'
        else:
            posicao = 'futuro'

        emps_m = empenhos_por_mes.get(ym, [])
        fats_m = faturas_por_mes.get(ym, [])

        val_emp_mensal = Decimal('0.00')
        val_liq_mensal = Decimal('0.00')
        val_emp_anual_rateio = Decimal('0.00')
        val_liq_anual_rateio = Decimal('0.00')
        empenhos_nums = []

        emp_din_liq_map = {e['id']: Decimal(str(e['valor_liquidado'])).quantize(Decimal('0.01')) for e in empenhos_list}
        emp_din_st_map = {e['id']: e['status'] for e in empenhos_list}

        for emp_obj, n_meses in emps_m:
            empenhos_nums.append(emp_obj.numero_empenho)
            v_e = Decimal(emp_obj.valor_empenhado or 0)
            v_l = emp_din_liq_map.get(emp_obj.id, Decimal('0.00'))
            if emp_obj.tipo == TipoEmpenhoContrato.MENSAL:
                val_emp_mensal += v_e
                val_liq_mensal += v_l
            else:
                div = Decimal(max(n_meses, 1))
                val_emp_anual_rateio += (v_e / div).quantize(Decimal('0.01'))
                val_liq_anual_rateio += (v_l / div).quantize(Decimal('0.01'))

        val_faturas_pagas_m = sum(
            (Decimal(f.valor or 0) for f in fats_m if f.status == StatusFaturaContrato.PAGA),
            Decimal('0.00')
        )
        val_faturas_lancadas_m = sum(
            (Decimal(f.valor or 0) for f in fats_m if f.status != StatusFaturaContrato.GLOSADA),
            Decimal('0.00')
        )
        tem_fatura_paga = any(f.status == StatusFaturaContrato.PAGA for f in fats_m)
        tem_empenho_mensal_pago = any(
            e.tipo == TipoEmpenhoContrato.MENSAL and emp_din_st_map.get(e.id) in (StatusEmpenhoContrato.PAGO, StatusEmpenhoContrato.PARCIAL)
            for e, _ in emps_m
        )

        # Quando há faturas lançadas no mês, o valor pago do mês reflete exatamente as faturas pagas
        # em relação ao valor mensal devido; sem faturas no mês, utiliza a liquidação dos empenhos.
        if len(fats_m) > 0:
            valor_pago_m = val_faturas_pagas_m
        else:
            valor_pago_m = val_liq_mensal + val_liq_anual_rateio
        encerrado_manual = (ym in comp_encerradas)
        valor_empenhado_m = val_emp_mensal + val_emp_anual_rateio
        valor_falta_m = Decimal('0.00') if encerrado_manual else (max(Decimal('0.00'), valor_mensal_ref - valor_pago_m) if valor_mensal_ref > 0 else Decimal('0.00'))
        valor_falta_lancar_m = Decimal('0.00') if encerrado_manual else (max(Decimal('0.00'), valor_mensal_ref - val_faturas_lancadas_m) if valor_mensal_ref > 0 else Decimal('0.00'))
        mes_completo_lancado_m = bool(encerrado_manual or (valor_mensal_ref > 0 and val_faturas_lancadas_m >= (valor_mensal_ref * Decimal('0.99'))))
        pct_pago_mes_m = (
            min(100.0, round(float((valor_pago_m / valor_mensal_ref) * Decimal('100')), 1))
            if valor_mensal_ref > 0 else (100.0 if valor_pago_m > 0 else 0.0)
        )

        esta_pago = False
        if encerrado_manual:
            esta_pago = True
        elif valor_mensal_ref > 0:
            esta_pago = (valor_pago_m >= (valor_mensal_ref * Decimal('0.99')))
        elif tem_fatura_paga or tem_empenho_mensal_pago or valor_pago_m > 0:
            esta_pago = True

        if esta_pago:
            meses_pagos_count += 1
            if posicao == 'anterior':
                meses_pagos_antes_count += 1
            elif posicao == 'futuro':
                meses_pagos_depois_count += 1
            elif posicao == 'atual':
                mes_atual_pago = True

            status_mes = 'pago_antecipado' if posicao == 'futuro' else 'pago'
            if encerrado_manual:
                status_mes_label = 'Finalizado como Pago (Antecipado)' if posicao == 'futuro' else 'Finalizado como Pago (Manual)'
            else:
                status_mes_label = 'Pago (Antecipado)' if posicao == 'futuro' else 'Pago Completamente'
        elif valor_pago_m > 0:
            status_mes = 'parcial'
            status_mes_label = f'Pago Parcialmente ({pct_pago_mes_m}%)'
            if posicao in ('anterior', 'atual') and contrato.status != StatusContrato.ENCERRADO:
                meses_alerta.append({
                    'ym': ym,
                    'label': abrev_lbl,
                    'mm_yyyy': mm_yyyy,
                    'posicao': posicao,
                    'motivo': f'Pagamento parcial (falta {format_brl(valor_falta_m)})',
                    'valor_falta_fmt': format_brl(valor_falta_m),
                })
                if posicao == 'atual':
                    tem_alerta_mes_atual = True
        elif posicao == 'atual' and contrato.status != StatusContrato.ENCERRADO:
            status_mes = 'alerta_mes_atual'
            status_mes_label = 'Mês Atual Não Pago'
            tem_alerta_mes_atual = True
            meses_alerta.append({
                'ym': ym,
                'label': abrev_lbl,
                'mm_yyyy': mm_yyyy,
                'posicao': posicao,
                'motivo': 'Empenho/pagamento do mês atual em aberto',
                'valor_falta_fmt': format_brl(valor_mensal_ref),
            })
        elif posicao == 'anterior' and contrato.status != StatusContrato.ENCERRADO:
            status_mes = 'atrasado'
            status_mes_label = 'Não Pago (Atraso)'
            meses_alerta.append({
                'ym': ym,
                'label': abrev_lbl,
                'mm_yyyy': mm_yyyy,
                'posicao': posicao,
                'motivo': 'Mês anterior sem pagamento liquidado',
                'valor_falta_fmt': format_brl(valor_mensal_ref),
            })
        else:
            status_mes = 'previsto'
            status_mes_label = 'Previsto'

        soma_pago_cronograma += valor_pago_m

        cronograma_meses.append({
            'ym': ym,
            'mm_yyyy': mm_yyyy,
            'label': abrev_lbl,
            'posicao': posicao,
            'status_mes': status_mes,
            'status_mes_label': status_mes_label,
            'esta_pago': esta_pago,
            'encerrado_manual': encerrado_manual,
            'empenhos_nums': list(dict.fromkeys(empenhos_nums)),
            'qtd_empenhos': len(emps_m),
            'qtd_faturas': len(fats_m),
            'valor_previsto': float(valor_mensal_ref),
            'valor_previsto_fmt': format_brl(valor_mensal_ref),
            'valor_empenhado': float(valor_empenhado_m),
            'valor_empenhado_fmt': format_brl(valor_empenhado_m),
            'valor_pago': float(valor_pago_m),
            'valor_pago_fmt': format_brl(valor_pago_m),
            'pct_pago_mes': pct_pago_mes_m,
            'valor_falta': float(valor_falta_m),
            'valor_falta_fmt': format_brl(valor_falta_m),
            'valor_falta_raw': format_brl_num(valor_falta_m if valor_falta_m > 0 else valor_mensal_ref),
            'valor_lancado': float(val_faturas_lancadas_m),
            'valor_lancado_fmt': format_brl(val_faturas_lancadas_m),
            'valor_falta_lancar': float(valor_falta_lancar_m),
            'valor_falta_lancar_fmt': format_brl(valor_falta_lancar_m),
            'valor_falta_lancar_raw': format_brl_num(valor_falta_lancar_m) if valor_falta_lancar_m > 0 else '',
            'mes_completo_lancado': mes_completo_lancado_m,
        })

    # 4. Consolida totais globais da vigência inteira e recorte exato pelo período filtrado (ano / personalizado)
    soma_faturas_pagas_total = sum(
        (Decimal(f.valor or 0) for f in faturas_objs if f.status == StatusFaturaContrato.PAGA),
        Decimal('0.00')
    )
    if len(faturas_objs) > 0:
        valor_ja_pago_global = max(soma_pago_cronograma, soma_faturas_pagas_total)
    else:
        valor_ja_pago_global = max(soma_pago_cronograma, total_liquidado_empenhos)

    valor_total_contrato_global = valor_total_contrato
    total_meses_global = total_meses
    meses_pagos_global = meses_pagos_count
    cronograma_meses_global = cronograma_meses

    # 5. Agrupa cronograma mês a mês por ANO (essencial para contratos longos de até 10 anos)
    alertas_por_ano = {}
    for al_m in meses_alerta:
        al_ano = (al_m.get('ym') or '')[:4]
        if al_ano:
            alertas_por_ano[al_ano] = alertas_por_ano.get(al_ano, 0) + 1

    crono_anos_map = {}
    for m_item in cronograma_meses_global:
        ano_k = (m_item.get('ym') or '')[:4] or str(today.year)
        crono_anos_map.setdefault(ano_k, []).append(m_item)

    ano_ini_filtro = (ym_inicio or '')[:4]
    ano_fim_filtro = (ym_fim or '')[:4]
    cronograma_por_ano = []
    for ano_k in sorted(crono_anos_map.keys()):
        ms_ano = crono_anos_map[ano_k]
        tot_m_ano = len(ms_ano)
        pagos_m_ano = sum(1 for m in ms_ano if m['esta_pago'])
        ant_m_ano = sum(1 for m in ms_ano if m['status_mes'] == 'pago_antecipado')
        parc_m_ano = sum(1 for m in ms_ano if m['status_mes'] == 'parcial')
        al_ano = alertas_por_ano.get(ano_k, 0)
        s_prev_ano = sum((Decimal(str(m['valor_previsto'])) for m in ms_ano), Decimal('0.00'))
        s_pago_ano = sum((Decimal(str(m['valor_pago'])) for m in ms_ano), Decimal('0.00'))
        s_falta_ano = sum((Decimal(str(m['valor_falta'])) for m in ms_ano), Decimal('0.00'))
        pct_pago_ano = (
            min(100.0, round(float((s_pago_ano / s_prev_ano) * Decimal('100')), 1))
            if s_prev_ano > 0 else (100.0 if pagos_m_ano == tot_m_ano and tot_m_ano > 0 else 0.0)
        )
        pct_meses_ano = min(100.0, round((pagos_m_ano / tot_m_ano) * 100.0, 1)) if tot_m_ano > 0 else 0.0
        prox_aberto = next((m for m in ms_ano if not m['mes_completo_lancado']), ms_ano[0] if ms_ano else None)
        is_ano_atual = (ano_k == str(today.year))
        if ano_ini_filtro or ano_fim_filtro:
            exp_padrao = bool((not ano_ini_filtro or ano_k >= ano_ini_filtro) and (not ano_fim_filtro or ano_k <= ano_fim_filtro))
        else:
            exp_padrao = bool(is_ano_atual or al_ano > 0)
        cronograma_por_ano.append({
            'ano': ano_k,
            'meses': ms_ano,
            'total_meses': tot_m_ano,
            'meses_pagos': pagos_m_ano,
            'meses_antecipados': ant_m_ano,
            'meses_parciais': parc_m_ano,
            'total_alertas': al_ano,
            'soma_previsto': float(s_prev_ano),
            'soma_previsto_fmt': format_brl(s_prev_ano),
            'soma_pago': float(s_pago_ano),
            'soma_pago_fmt': format_brl(s_pago_ano),
            'soma_falta': float(s_falta_ano),
            'soma_falta_fmt': format_brl(s_falta_ano),
            'pct_pago_ano': pct_pago_ano,
            'pct_meses_pagos': pct_meses_ano,
            'is_ano_atual': is_ano_atual,
            'expandido_padrao': exp_padrao,
            'mes_sugerido_input': prox_aberto['mm_yyyy'] if prox_aberto else f"01/{ano_k}",
            'valor_sugerido_raw': (
                prox_aberto['valor_falta_lancar_raw']
                if (prox_aberto and prox_aberto.get('valor_falta_lancar_raw'))
                else format_brl_num(valor_mensal_ref)
            ),
        })
    if cronograma_por_ano and not any(a['expandido_padrao'] for a in cronograma_por_ano):
        cronograma_por_ano[0]['expandido_padrao'] = True

    # 6. Recorte dos KPIs e barra de execução para o período filtrado (ano atual, ano selecionado ou personalizado)
    if ym_inicio or ym_fim:
        cronograma_p = [
            m for m in cronograma_meses_global
            if (not ym_inicio or m['ym'] >= ym_inicio) and (not ym_fim or m['ym'] <= ym_fim)
        ]
        total_meses_p = len(cronograma_p)
        meses_pagos_p = sum(1 for m in cronograma_p if m['esta_pago'])
        meses_pagos_antes_p = sum(1 for m in cronograma_p if m['esta_pago'] and m['posicao'] == 'anterior')
        meses_pagos_depois_p = sum(1 for m in cronograma_p if m['esta_pago'] and m['posicao'] == 'futuro')
        meses_alerta_p = [
            a for a in meses_alerta
            if (not ym_inicio or a['ym'] >= ym_inicio) and (not ym_fim or a['ym'] <= ym_fim)
        ]
        tem_alerta_mes_atual_p = any(a['posicao'] == 'atual' for a in meses_alerta_p)
        mes_atual_pago_p = any(m['posicao'] == 'atual' and m['esta_pago'] for m in cronograma_p)

        valor_total_p = sum((Decimal(str(m['valor_previsto'])) for m in cronograma_p), Decimal('0.00'))
        valor_ja_pago_p = sum((Decimal(str(m['valor_pago'])) for m in cronograma_p), Decimal('0.00'))
        valor_falta_p = sum((Decimal(str(m['valor_falta'])) for m in cronograma_p), Decimal('0.00'))
        total_empenhado_p = sum((Decimal(str(m['valor_empenhado'])) for m in cronograma_p), Decimal('0.00'))
    else:
        cronograma_p = cronograma_meses_global
        total_meses_p = total_meses_global
        meses_pagos_p = meses_pagos_global
        meses_pagos_antes_p = meses_pagos_antes_count
        meses_pagos_depois_p = meses_pagos_depois_count
        meses_alerta_p = meses_alerta
        tem_alerta_mes_atual_p = tem_alerta_mes_atual
        mes_atual_pago_p = mes_atual_pago

        valor_total_p = valor_total_contrato_global
        valor_ja_pago_p = valor_ja_pago_global
        valor_falta_p = (
            sum((Decimal(str(m['valor_falta'])) for m in cronograma_meses_global), Decimal('0.00'))
            if len(cronograma_meses_global) > 0
            else max(Decimal('0.00'), valor_total_contrato_global - valor_ja_pago_global)
        )
        total_empenhado_p = total_empenhado

    pct_empenhado_total_p = (
        min(100.0, round(float((total_empenhado_p / valor_total_p) * Decimal('100')), 1))
        if valor_total_p > 0 else 0.0
    )
    pct_executado_p = (
        min(100.0, round(float((valor_ja_pago_p / valor_total_p) * Decimal('100')), 1))
        if valor_total_p > 0
        else (100.0 if (total_meses_p > 0 and meses_pagos_p == total_meses_p) else 0.0)
    )
    valor_empenhado_pendente_p = max(Decimal('0.00'), total_empenhado_p - valor_ja_pago_p)
    pct_empenhado_pendente_p = (
        min(max(0.0, round(100.0 - pct_executado_p, 1)), round(float((valor_empenhado_pendente_p / valor_total_p) * Decimal('100')), 1))
        if valor_total_p > 0
        else 0.0
    )
    pct_falta_p = max(0.0, round(100.0 - pct_executado_p, 1)) if total_meses_p > 0 else 0.0
    meses_ate_hoje_p = sum(1 for m in cronograma_p if m['posicao'] in ('anterior', 'atual'))
    pct_tempo_decorrido_p = (
        min(100.0, round((meses_ate_hoje_p / total_meses_p) * 100.0, 1))
        if total_meses_p > 0
        else 0.0
    )
    pct_meses_pagos_p = (
        min(100.0, round((meses_pagos_p / total_meses_p) * 100.0, 1))
        if total_meses_p > 0
        else 0.0
    )
    if len(meses_alerta_p) > 0:
        ritmo_status = 'atrasado'
        ritmo_label = 'Atenção: pendência no período'
    elif total_meses_p == 0:
        ritmo_status = 'em_dia'
        ritmo_label = 'Sem vigência neste período'
    elif pct_executado_p > pct_tempo_decorrido_p + 2:
        ritmo_status = 'adiantado'
        ritmo_label = 'Adiantado no cronograma'
    else:
        ritmo_status = 'em_dia'
        ritmo_label = 'Em dia com o período'

    meses_restantes_p = max(0, total_meses_p - meses_pagos_p)

    return {
        'empenhos': empenhos_list,
        'total_empenhos': len(empenhos_list),
        'cronograma_meses': cronograma_p,
        'cronograma_meses_global': cronograma_meses_global,
        'cronograma_por_ano': cronograma_por_ano,
        'total_anos_contrato': len(cronograma_por_ano),
        'vigente_no_periodo': total_meses_p > 0,
        'total_meses': total_meses_p,
        'total_meses_global': total_meses_global,
        'meses_pagos_count': meses_pagos_p,
        'meses_pagos_global': meses_pagos_global,
        'meses_pagos_antes_count': meses_pagos_antes_p,
        'meses_pagos_depois_count': meses_pagos_depois_p,
        'meses_restantes_count': meses_restantes_p,
        'mes_atual_ym': atual_ym,
        'mes_atual_pago': mes_atual_pago_p,
        'meses_alerta': meses_alerta_p,
        'total_alertas': len(meses_alerta_p),
        'tem_alerta': len(meses_alerta_p) > 0,
        'tem_alerta_mes_atual': tem_alerta_mes_atual_p,
        'valor_total_contrato': valor_total_p,
        'valor_total_contrato_fmt': format_brl(valor_total_p),
        'valor_total_contrato_global': valor_total_contrato_global,
        'valor_total_contrato_global_fmt': format_brl(valor_total_contrato_global),
        'total_empenhado': total_empenhado_p,
        'total_empenhado_fmt': format_brl(total_empenhado_p),
        'total_empenhado_global': total_empenhado,
        'total_empenhado_global_fmt': format_brl(total_empenhado),
        'pct_empenhado_total': pct_empenhado_total_p,
        'valor_empenhado_pendente': valor_empenhado_pendente_p,
        'valor_empenhado_pendente_fmt': format_brl(valor_empenhado_pendente_p),
        'valor_ja_pago': valor_ja_pago_p,
        'valor_ja_pago_fmt': format_brl(valor_ja_pago_p),
        'valor_falta_finalizar': valor_falta_p,
        'valor_falta_finalizar_fmt': format_brl(valor_falta_p),
        'pct_executado': pct_executado_p,
        'pct_empenhado_pendente': pct_empenhado_pendente_p,
        'pct_falta': pct_falta_p,
        'pct_tempo_decorrido': pct_tempo_decorrido_p,
        'pct_meses_pagos': pct_meses_pagos_p,
        'ritmo_status': ritmo_status,
        'ritmo_label': ritmo_label,
    }


def build_contratos_dashboard_summary(today=None, ym_inicio=None, ym_fim=None):
    """Resumo consolidado de contratos e empenhos (referente ao ano atual por padrão) para exibição no Painel Geral."""
    if today is None:
        today = timezone.localdate()
    if ym_inicio is None and ym_fim is None:
        ym_inicio = f"{today.year:04d}-01"
        ym_fim = f"{today.year:04d}-12"

    contratos = list(
        Contrato.objects.all()
        .prefetch_related('faturas', 'empenhos')
        .order_by('-criado_em', 'numero_contrato')
    )
    vigentes = [c for c in contratos if c.status in (StatusContrato.VIGENTE, StatusContrato.EM_RENOVACAO)]

    soma_mensal_vigente = Decimal('0.00')
    soma_anual_vigente = Decimal('0.00')
    soma_total_contratos = Decimal('0.00')
    soma_ja_pago = Decimal('0.00')
    soma_falta_finalizar = Decimal('0.00')
    soma_empenhado = Decimal('0.00')
    alertas_contratos = []
    contratos_resumo_list = []

    for c in vigentes:
        fin = calcular_resumo_financeiro_contrato(c, today=today, ym_inicio=ym_inicio, ym_fim=ym_fim)
        if not fin['vigente_no_periodo']:
            continue
        soma_mensal_vigente += Decimal(c.valor_mensal or 0)
        soma_anual_vigente += fin['valor_total_contrato']
        soma_total_contratos += fin['valor_total_contrato']
        soma_ja_pago += fin['valor_ja_pago']
        soma_falta_finalizar += fin['valor_falta_finalizar']
        soma_empenhado += fin['total_empenhado']

        if fin['tem_alerta']:
            alertas_contratos.append({
                'contrato_id': c.id,
                'numero_contrato': c.numero_contrato,
                'empresa': c.empresa_contratada or c.objeto[:45],
                'tem_alerta_mes_atual': fin['tem_alerta_mes_atual'],
                'meses_alerta': fin['meses_alerta'],
                'total_alertas': fin['total_alertas'],
            })

        contratos_resumo_list.append({
            'id': c.id,
            'numero_contrato': c.numero_contrato,
            'objeto': c.objeto,
            'empresa_contratada': c.empresa_contratada or '',
            'status': c.status,
            'status_display': c.get_status_display(),
            'data_inicio': c.data_inicio.strftime('%d/%m/%Y') if c.data_inicio else '-',
            'data_fim': c.data_fim.strftime('%d/%m/%Y') if c.data_fim else '-',
            'valor_mensal_fmt': format_brl(c.valor_mensal),
            'valor_anual_fmt': format_brl(c.valor_anual),
            'valor_total_contrato_fmt': fin['valor_total_contrato_fmt'],
            'total_empenhado_fmt': fin['total_empenhado_fmt'],
            'valor_empenhado_pendente_fmt': fin['valor_empenhado_pendente_fmt'],
            'valor_ja_pago_fmt': fin['valor_ja_pago_fmt'],
            'valor_falta_finalizar_fmt': fin['valor_falta_finalizar_fmt'],
            'pct_executado': fin['pct_executado'],
            'pct_empenhado_pendente': fin['pct_empenhado_pendente'],
            'pct_falta': fin['pct_falta'],
            'pct_tempo_decorrido': fin['pct_tempo_decorrido'],
            'pct_meses_pagos': fin['pct_meses_pagos'],
            'ritmo_status': fin['ritmo_status'],
            'ritmo_label': fin['ritmo_label'],
            'meses_pagos_count': fin['meses_pagos_count'],
            'total_meses': fin['total_meses'],
            'meses_restantes_count': fin['meses_restantes_count'],
            'total_empenhos': fin['total_empenhos'],
            'tem_alerta': fin['tem_alerta'],
            'tem_alerta_mes_atual': fin['tem_alerta_mes_atual'],
            'mes_atual_pago': fin['mes_atual_pago'],
            'total_alertas': fin['total_alertas'],
        })

    pct_global = (
        min(100.0, round(float((soma_ja_pago / soma_total_contratos) * Decimal('100')), 1))
        if soma_total_contratos > 0
        else 0.0
    )
    soma_empenhado_pendente = max(Decimal('0.00'), soma_empenhado - soma_ja_pago)
    pct_empenhado_pendente_global = (
        min(max(0.0, round(100.0 - pct_global, 1)), round(float((soma_empenhado_pendente / soma_total_contratos) * Decimal('100')), 1))
        if soma_total_contratos > 0
        else 0.0
    )

    return {
        'ano_referencia': today.year,
        'total_contratos': len(contratos),
        'total_vigentes': len(contratos_resumo_list),
        'soma_mensal_fmt': format_brl(soma_mensal_vigente),
        'soma_anual_fmt': format_brl(soma_anual_vigente),
        'soma_total_contratos_fmt': format_brl(soma_total_contratos),
        'soma_empenhado_fmt': format_brl(soma_empenhado),
        'soma_empenhado_pendente_fmt': format_brl(soma_empenhado_pendente),
        'soma_ja_pago_fmt': format_brl(soma_ja_pago),
        'soma_falta_finalizar_fmt': format_brl(soma_falta_finalizar),
        'pct_global': pct_global,
        'pct_empenhado_pendente_global': pct_empenhado_pendente_global,
        'alertas_contratos': alertas_contratos,
        'total_contratos_com_alerta': len(alertas_contratos),
        'contratos_list': contratos_resumo_list,
    }


def parse_decimal_brl(val, default=Decimal('0.00')):
    """
    Converte strings monetárias em formato brasileiro (ex: '12.345,67', 'R$ 1.200,50')
    ou internacional ('12345.67') para Decimal com 2 casas decimais.
    """
    if val is None or val == '':
        return default
    if isinstance(val, Decimal):
        return val
    s = str(val).strip().replace('R$', '').replace(' ', '')
    if not s:
        return default
    if ',' in s and '.' in s:
        # Formato pt-BR: 1.234,56 -> 1234.56
        s = s.replace('.', '').replace(',', '.')
    elif ',' in s:
        s = s.replace(',', '.')
    try:
        return Decimal(s).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        return default


def format_brl_num(val):
    """Formata Decimal/float com separador de milhar e vírgula decimal: '12.345,67'."""
    try:
        d = Decimal(val or 0).quantize(Decimal('0.01'))
    except (InvalidOperation, ValueError):
        d = Decimal('0.00')
    return f"{d:,.2f}".replace(',', 'X').replace('.', ',').replace('X', '.')


def format_brl(val):
    """Formata Decimal/float em moeda brasileira: 'R$ 12.345,67'."""
    return f"R$ {format_brl_num(val)}"


def parse_optional_date(val):
    if not val:
        return None
    s = str(val).strip()
    for fmt in ('%Y-%m-%d', '%d/%m/%Y'):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def montar_dados_contrato(c, today=None, ym_inicio=None, ym_fim=None):
    """Monta dicionário completo de um contrato (resumo financeiro do período/ano, empenhos, meses, faturas agrupadas e anexos)."""
    if today is None:
        today = timezone.localdate()

    faturas_objs = list(c.faturas.all().order_by('-data_emissao', '-id'))
    fin_c = calcular_resumo_financeiro_contrato(c, today=today, ym_inicio=ym_inicio, ym_fim=ym_fim)

    faturas_list = []
    faturas_grupos_map = {}
    soma_faturas_c = Decimal('0.00')
    faturas_pagas_c = 0
    valor_meta_mensal_c = Decimal(c.valor_mensal or 0)
    if valor_meta_mensal_c <= 0 and c.valor_anual and c.valor_anual > 0:
        valor_meta_mensal_c = (Decimal(c.valor_anual) / Decimal('12')).quantize(Decimal('0.01'))

    for fat in faturas_objs:
        val_fat = Decimal(fat.valor or 0)
        soma_faturas_c += val_fat
        if fat.status == StatusFaturaContrato.PAGA:
            faturas_pagas_c += 1
        emp_vincs = normalizar_empenhos_fatura(fat)
        pct_fat_mes = (
            min(100.0, round(float((val_fat / valor_meta_mensal_c) * Decimal('100')), 1))
            if valor_meta_mensal_c > 0 else (100.0 if val_fat > 0 else 0.0)
        )
        fat_dict = {
            'id': fat.id,
            'contrato_id': c.id,
            'competencia': fat.competencia,
            'numero_fatura': fat.numero_fatura,
            'numero_processo': fat.numero_processo or '',
            'numero_empenho': fat.numero_empenho or (' + '.join(x['numero_empenho'] for x in emp_vincs)),
            'empenhos_vinculados': emp_vincs,
            'empenhos_vinculados_json': json.dumps(emp_vincs),
            'qtd_empenhos': len(emp_vincs),
            'valor': float(val_fat),
            'valor_fmt': format_brl(val_fat),
            'valor_raw': format_brl_num(val_fat),
            'pct_do_mes': pct_fat_mes,
            'data_emissao': fat.data_emissao.strftime('%d/%m/%Y') if fat.data_emissao else '',
            'data_emissao_iso': fat.data_emissao.isoformat() if fat.data_emissao else '',
            'data_vencimento': fat.data_vencimento.strftime('%d/%m/%Y') if fat.data_vencimento else '',
            'data_vencimento_iso': fat.data_vencimento.isoformat() if fat.data_vencimento else '',
            'data_pagamento': fat.data_pagamento.strftime('%d/%m/%Y') if fat.data_pagamento else '',
            'data_pagamento_iso': fat.data_pagamento.isoformat() if fat.data_pagamento else '',
            'status': fat.status,
            'status_display': fat.get_status_display(),
            'observacao': fat.observacao or '',
            'documento_url': fat.documento.url if fat.documento else '',
        }
        faturas_list.append(fat_dict)

        ym_key = parse_competencia_ym(fat.competencia) or f"raw:{fat.competencia.strip().lower()}"
        if ym_key not in faturas_grupos_map:
            if not ym_key.startswith('raw:'):
                mm_yyyy_f, abrev_f = format_competencia_br(ym_key)
                comp_display = f"{abrev_f} ({mm_yyyy_f})"
                comp_input = mm_yyyy_f
            else:
                comp_display = fat.competencia
                comp_input = fat.competencia
            faturas_grupos_map[ym_key] = {
                'ym': '' if ym_key.startswith('raw:') else ym_key,
                'sort_key': ym_key if not ym_key.startswith('raw:') else '0000-00',
                'competencia_display': comp_display,
                'competencia_input': comp_input,
                'faturas': [],
                'soma_lancado': Decimal('0.00'),
                'soma_pago': Decimal('0.00'),
                'qtd_pagas': 0,
            }
        grp = faturas_grupos_map[ym_key]
        grp['faturas'].append(fat_dict)
        if fat.status != StatusFaturaContrato.GLOSADA:
            grp['soma_lancado'] += val_fat
        if fat.status == StatusFaturaContrato.PAGA:
            grp['soma_pago'] += val_fat
            grp['qtd_pagas'] += 1

    comp_encerradas_c = _normalizar_competencias_encerradas(c)
    faturas_por_mes = []
    for grp in sorted(faturas_grupos_map.values(), key=lambda g: g['sort_key'], reverse=True):
        s_lanc = grp['soma_lancado']
        s_pago = grp['soma_pago']
        ym_lookup = grp['ym'] or (grp['competencia_input'] or '').strip().lower()
        encerrado_manual = bool(ym_lookup and ym_lookup in comp_encerradas_c)
        falta_pago = Decimal('0.00') if encerrado_manual else (max(Decimal('0.00'), valor_meta_mensal_c - s_pago) if valor_meta_mensal_c > 0 else Decimal('0.00'))
        falta_lancar = Decimal('0.00') if encerrado_manual else (max(Decimal('0.00'), valor_meta_mensal_c - s_lanc) if valor_meta_mensal_c > 0 else Decimal('0.00'))
        pct_pago = (
            min(100.0, round(float((s_pago / valor_meta_mensal_c) * Decimal('100')), 1))
            if valor_meta_mensal_c > 0 else (100.0 if s_pago > 0 else 0.0)
        )
        pct_lanc = (
            min(100.0, round(float((s_lanc / valor_meta_mensal_c) * Decimal('100')), 1))
            if valor_meta_mensal_c > 0 else (100.0 if s_lanc > 0 else 0.0)
        )
        mes_completo_pago_valor = (s_pago >= valor_meta_mensal_c * Decimal('0.99')) if valor_meta_mensal_c > 0 else (grp['qtd_pagas'] == len(grp['faturas']) and grp['qtd_pagas'] > 0)
        mes_completo_pago = bool(encerrado_manual or mes_completo_pago_valor)
        mes_completo_lancado = bool(encerrado_manual or ((s_lanc >= valor_meta_mensal_c * Decimal('0.99')) if valor_meta_mensal_c > 0 else True))
        if encerrado_manual and not mes_completo_pago_valor:
            status_pag_mes = 'completo'
            status_pag_label = f'Finalizado como Pago ({pct_pago}% · Manual)'
        elif mes_completo_pago:
            status_pag_mes = 'completo'
            status_pag_label = f'Pago Completamente ({pct_pago}%)'
        elif s_pago > 0:
            status_pag_mes = 'parcial'
            status_pag_label = f'Pago Parcialmente ({pct_pago}%)'
        else:
            status_pag_mes = 'aberto'
            status_pag_label = 'Em Aberto (0% pago)'
        faturas_por_mes.append({
            'ym': grp['ym'],
            'competencia_display': grp['competencia_display'],
            'competencia_input': grp['competencia_input'],
            'faturas': grp['faturas'],
            'qtd_notas': len(grp['faturas']),
            'qtd_pagas': grp['qtd_pagas'],
            'soma_lancado': float(s_lanc),
            'soma_lancado_fmt': format_brl(s_lanc),
            'soma_pago': float(s_pago),
            'soma_pago_fmt': format_brl(s_pago),
            'valor_meta_mes': float(valor_meta_mensal_c),
            'valor_meta_mes_fmt': format_brl(valor_meta_mensal_c),
            'falta_pago': float(falta_pago),
            'falta_pago_fmt': format_brl(falta_pago),
            'falta_pago_raw': format_brl_num(falta_pago if falta_pago > 0 else valor_meta_mensal_c),
            'falta_lancar': float(falta_lancar),
            'falta_lancar_fmt': format_brl(falta_lancar),
            'falta_lancar_raw': format_brl_num(falta_lancar if falta_lancar > 0 else valor_meta_mensal_c),
            'pct_pago_mes': pct_pago,
            'pct_lancado_mes': pct_lanc,
            'mes_completo_pago': mes_completo_pago,
            'mes_completo_lancado': mes_completo_lancado,
            'encerrado_manualmente': encerrado_manual,
            'status_pagamento_mes': status_pag_mes,
            'status_pagamento_label': status_pag_label,
        })

    # Organiza cada ano dentro do período do contrato em uma seção recolhível para Faturas / NFs
    faturas_mes_por_ano_map = {}
    for g_m in faturas_por_mes:
        ym_g = g_m.get('ym') or ''
        ano_g = ym_g[:4] if (len(ym_g) >= 4 and ym_g[:4].isdigit()) else 'Outros'
        faturas_mes_por_ano_map.setdefault(ano_g, []).append(g_m)

    crono_por_ano_dict = {a['ano']: a for a in fin_c['cronograma_por_ano']}
    anos_ordenados_fats = [a['ano'] for a in fin_c['cronograma_por_ano']]
    for ano_extra in sorted(faturas_mes_por_ano_map.keys()):
        if ano_extra not in anos_ordenados_fats:
            anos_ordenados_fats.append(ano_extra)

    faturas_por_ano = []
    for ano_k in anos_ordenados_fats:
        meses_f_ano = faturas_mes_por_ano_map.get(ano_k, [])
        crono_a = crono_por_ano_dict.get(ano_k)
        qtd_notas_ano = sum(g['qtd_notas'] for g in meses_f_ano)
        qtd_pagas_ano = sum(g['qtd_pagas'] for g in meses_f_ano)
        qtd_enc_ano = sum(1 for g in meses_f_ano if g['encerrado_manualmente'])
        s_lanc_ano = sum((Decimal(str(g['soma_lancado'])) for g in meses_f_ano), Decimal('0.00'))
        s_pago_ano = sum((Decimal(str(g['soma_pago'])) for g in meses_f_ano), Decimal('0.00'))
        tot_meses_vig = crono_a['total_meses'] if crono_a else len(meses_f_ano)
        meses_pagos_vig = crono_a['meses_pagos'] if crono_a else sum(1 for g in meses_f_ano if g['mes_completo_pago'])
        tot_alertas_ano = crono_a['total_alertas'] if crono_a else 0
        meta_ano_dec = (
            Decimal(str(crono_a['soma_previsto']))
            if crono_a
            else (valor_meta_mensal_c * Decimal(max(len(meses_f_ano), 1)))
        )
        pct_pago_f_ano = (
            min(100.0, round(float((s_pago_ano / meta_ano_dec) * Decimal('100')), 1))
            if meta_ano_dec > 0 else (100.0 if s_pago_ano > 0 else 0.0)
        )
        is_ano_atual_f = (ano_k == str(today.year))
        ano_ini_f = (ym_inicio or '')[:4]
        ano_fim_f = (ym_fim or '')[:4]
        if ano_ini_f or ano_fim_f:
            exp_padrao_f = bool((not ano_ini_f or ano_k >= ano_ini_f) and (not ano_fim_f or ano_k <= ano_fim_f))
        else:
            exp_padrao_f = bool(is_ano_atual_f)
        faturas_por_ano.append({
            'ano': ano_k,
            'meses_faturas': meses_f_ano,
            'qtd_notas': qtd_notas_ano,
            'qtd_pagas': qtd_pagas_ano,
            'qtd_meses_com_fatura': len(meses_f_ano),
            'qtd_meses_encerrados': qtd_enc_ano,
            'total_meses_vigencia': tot_meses_vig,
            'meses_pagos_vigencia': meses_pagos_vig,
            'total_alertas': tot_alertas_ano,
            'soma_lancado': float(s_lanc_ano),
            'soma_lancado_fmt': format_brl(s_lanc_ano),
            'soma_pago': float(s_pago_ano),
            'soma_pago_fmt': format_brl(s_pago_ano),
            'valor_meta_ano': float(meta_ano_dec),
            'valor_meta_ano_fmt': format_brl(meta_ano_dec),
            'pct_pago_ano': pct_pago_f_ano,
            'is_ano_atual': is_ano_atual_f,
            'expandido_padrao': exp_padrao_f,
            'mes_sugerido_input': crono_a['mes_sugerido_input'] if crono_a else (f"01/{ano_k}" if ano_k.isdigit() else ''),
            'valor_sugerido_raw': crono_a['valor_sugerido_raw'] if crono_a else format_brl_num(valor_meta_mensal_c),
        })
    if faturas_por_ano and not any(a['expandido_padrao'] for a in faturas_por_ano):
        # Se o ano atual não está na vigência, expande o ano mais recente com faturas (ou o primeiro ano)
        com_fats = [a for a in faturas_por_ano if a['qtd_notas'] > 0]
        if com_fats:
            com_fats[-1]['expandido_padrao'] = True
        else:
            faturas_por_ano[0]['expandido_padrao'] = True

    anexos_list = [
        {
            'id': anx.id,
            'nome_arquivo': anx.nome_arquivo or 'Documento Anexo',
            'url': anx.arquivo.url if anx.arquivo else '',
            'criado_em': anx.criado_em.strftime('%d/%m/%Y') if anx.criado_em else '',
        }
        for anx in c.anexos.all().order_by('-criado_em', '-id')
    ]
    total_anexos_faturas = sum(1 for f in faturas_list if f.get('documento_url'))
    total_anexos_zip = len(anexos_list) + total_anexos_faturas

    # Opções únicas de empenhos existentes no contrato (para busca/seleção em Faturas e novos Empenhos)
    empenhos_opcoes = []
    seen_emp_nums = set()
    for emp_d in fin_c['empenhos']:
        num_k = (emp_d.get('numero_empenho') or '').strip()
        if not num_k or num_k.upper() in seen_emp_nums:
            continue
        seen_emp_nums.add(num_k.upper())
        empenhos_opcoes.append({
            'numero_empenho': num_k,
            'tipo_display': emp_d.get('tipo_display', ''),
            'periodo_label': emp_d.get('periodo_label', ''),
            'valor_empenhado': emp_d.get('valor_empenhado', 0),
            'valor_empenhado_fmt': emp_d.get('valor_empenhado_fmt', ''),
            'valor_liquidado': emp_d.get('valor_liquidado', 0),
            'valor_liquidado_fmt': emp_d.get('valor_liquidado_fmt', 'R$ 0,00'),
            'valor_restante': emp_d.get('valor_restante', 0),
            'valor_restante_fmt': emp_d.get('valor_restante_fmt', ''),
            'valor_restante_raw': emp_d.get('valor_restante_raw', ''),
            'status': emp_d.get('status', 'pendente'),
            'label': f"{num_k} · {emp_d.get('periodo_label', '')} · Valor: {emp_d.get('valor_empenhado_fmt', '')} · Falta: {emp_d.get('valor_restante_fmt', '')}",
        })
    if c.numero_empenho and c.numero_empenho.strip().upper() not in seen_emp_nums:
        empenhos_opcoes.append({
            'numero_empenho': c.numero_empenho.strip(),
            'tipo_display': 'Principal',
            'periodo_label': 'Contrato',
            'valor_empenhado_fmt': '',
            'label': f"{c.numero_empenho.strip()} (Empenho principal do contrato)",
        })

    return {
        'id': c.id,
        'numero_contrato': c.numero_contrato,
        'numero_processo_sei': c.numero_processo_sei or '',
        'objeto': c.objeto,
        'empresa_contratada': c.empresa_contratada or '',
        'valor_mensal': float(c.valor_mensal or 0),
        'valor_meta_mensal': float(valor_meta_mensal_c),
        'valor_mensal_fmt': format_brl(c.valor_mensal),
        'valor_mensal_raw': format_brl_num(c.valor_mensal),
        'valor_anual': float(c.valor_anual or 0),
        'valor_anual_fmt': format_brl(c.valor_anual),
        'valor_anual_raw': format_brl_num(c.valor_anual),
        'numero_empenho': c.numero_empenho or '',
        'data_inicio': c.data_inicio.strftime('%d/%m/%Y') if c.data_inicio else '',
        'data_inicio_iso': c.data_inicio.isoformat() if c.data_inicio else '',
        'data_fim': c.data_fim.strftime('%d/%m/%Y') if c.data_fim else '',
        'data_fim_iso': c.data_fim.isoformat() if c.data_fim else '',
        'status': c.status,
        'status_display': c.get_status_display(),
        'observacoes': c.observacoes or '',
        'anexos': anexos_list,
        'anexos_json': json.dumps(anexos_list),
        'total_anexos_contrato': len(anexos_list),
        'total_anexos_faturas': total_anexos_faturas,
        'total_anexos_zip': total_anexos_zip,
        'faturas': faturas_list,
        'faturas_por_mes': faturas_por_mes,
        'faturas_por_ano': faturas_por_ano,
        'faturas_por_mes_json': json.dumps([
            {
                'competencia_input': g['competencia_input'],
                'ym': g['ym'],
                'soma_pago': g['soma_pago'],
                'soma_lancado': g['soma_lancado'],
                'valor_meta_mes': g['valor_meta_mes'],
                'falta_pago': g['falta_pago'],
                'encerrado_manualmente': g['encerrado_manualmente'],
            }
            for g in faturas_por_mes
        ]),
        'competencias_encerradas_json': json.dumps(sorted(comp_encerradas_c)),
        'faturas_json': json.dumps(faturas_list),
        'total_faturas': len(faturas_list),
        'total_meses_faturados': len(faturas_por_mes),
        'faturas_pagas': faturas_pagas_c,
        'soma_faturas_fmt': format_brl(soma_faturas_c),
        # Empenhos & Cronograma Financeiro até o fim do contrato
        'empenhos': fin_c['empenhos'],
        'empenhos_json': json.dumps(fin_c['empenhos']),
        'empenhos_opcoes': empenhos_opcoes,
        'empenhos_opcoes_json': json.dumps(empenhos_opcoes),
        'total_empenhos': fin_c['total_empenhos'],
        'pct_empenhado_total': fin_c['pct_empenhado_total'],
        'cronograma_meses': fin_c['cronograma_meses'],
        'cronograma_meses_global': fin_c['cronograma_meses_global'],
        'cronograma_por_ano': fin_c['cronograma_por_ano'],
        'total_anos_contrato': fin_c['total_anos_contrato'],
        'vigente_no_periodo': fin_c['vigente_no_periodo'],
        'total_meses': fin_c['total_meses'],
        'total_meses_global': fin_c['total_meses_global'],
        'meses_pagos_count': fin_c['meses_pagos_count'],
        'meses_pagos_global': fin_c['meses_pagos_global'],
        'meses_pagos_antes_count': fin_c['meses_pagos_antes_count'],
        'meses_pagos_depois_count': fin_c['meses_pagos_depois_count'],
        'meses_restantes_count': fin_c['meses_restantes_count'],
        'mes_atual_ym': fin_c['mes_atual_ym'],
        'mes_atual_pago': fin_c['mes_atual_pago'],
        'meses_alerta': fin_c['meses_alerta'],
        'total_alertas': fin_c['total_alertas'],
        'tem_alerta': fin_c['tem_alerta'],
        'tem_alerta_mes_atual': fin_c['tem_alerta_mes_atual'],
        'valor_total_contrato': float(fin_c['valor_total_contrato']),
        'valor_total_contrato_fmt': fin_c['valor_total_contrato_fmt'],
        'valor_total_contrato_global': float(fin_c['valor_total_contrato_global']),
        'valor_total_contrato_global_fmt': fin_c['valor_total_contrato_global_fmt'],
        'total_empenhado_fmt': fin_c['total_empenhado_fmt'],
        'total_empenhado_global_fmt': fin_c['total_empenhado_global_fmt'],
        'valor_empenhado_pendente_fmt': fin_c['valor_empenhado_pendente_fmt'],
        'valor_ja_pago_fmt': fin_c['valor_ja_pago_fmt'],
        'valor_falta_finalizar_fmt': fin_c['valor_falta_finalizar_fmt'],
        'pct_executado': fin_c['pct_executado'],
        'pct_empenhado_pendente': fin_c['pct_empenhado_pendente'],
        'pct_falta': fin_c['pct_falta'],
        'pct_tempo_decorrido': fin_c['pct_tempo_decorrido'],
        'pct_meses_pagos': fin_c['pct_meses_pagos'],
        'ritmo_status': fin_c['ritmo_status'],
        'ritmo_label': fin_c['ritmo_label'],
    }


@login_required
@gestao_contratual_required
def contrato_detalhe_view(request, contrato_id):
    """Página dedicada com todos os detalhes, barra dinâmica por ano/período, meses, empenhos e faturas de um contrato."""
    today = timezone.localdate()
    contrato_obj = get_object_or_404(
        Contrato.objects.prefetch_related('faturas', 'anexos', 'empenhos'),
        id=contrato_id
    )
    # Coleta os anos existentes na vigência deste contrato para montar o filtro anual
    fin_anos_ref = calcular_resumo_financeiro_contrato(contrato_obj, today=today)
    anos_contrato = [int(a['ano']) for a in fin_anos_ref['cronograma_por_ano'] if str(a['ano']).isdigit()]
    if not anos_contrato:
        anos_contrato = [today.year]

    filtro_periodo = parse_filtro_periodo_contratos(
        request,
        today=today,
        anos_disponiveis=anos_contrato,
        fallback_primeiro_ano=True,
    )
    contrato_data = montar_dados_contrato(
        contrato_obj,
        today=today,
        ym_inicio=filtro_periodo['ym_inicio'],
        ym_fim=filtro_periodo['ym_fim'],
    )
    context = {
        'active_tab': 'gestao_contratual',
        'active_module': 'contratos',
        'c': contrato_data,
        'filtro_periodo': filtro_periodo,
        'anos_contrato': anos_contrato,
        'today': today.isoformat(),
        'today_ym': f"{today.year:04d}-{today.month:02d}",
        'today_month_label': f"{MONTH_ABBREV_PT[today.month]}/{today.year}",
        'status_contrato_choices': StatusContrato.choices,
        'status_fatura_choices': StatusFaturaContrato.choices,
        'tipo_empenho_choices': TipoEmpenhoContrato.choices,
        'status_empenho_choices': StatusEmpenhoContrato.choices,
    }
    return render(request, 'core/contrato_detalhe.html', context)


@login_required
@gestao_contratual_required
def contrato_form_view(request, contrato_id=None):
    """Página dedicada para cadastro de novo contrato ou edição completa de contrato existente."""
    today = timezone.localdate()
    contrato_data = None
    is_edit = False
    if contrato_id is not None:
        contrato_obj = get_object_or_404(
            Contrato.objects.prefetch_related('faturas', 'anexos', 'empenhos'),
            id=contrato_id
        )
        contrato_data = montar_dados_contrato(contrato_obj, today=today)
        is_edit = True

    context = {
        'active_tab': 'gestao_contratual',
        'active_module': 'contratos',
        'is_edit': is_edit,
        'c': contrato_data,
        'today': today.isoformat(),
        'today_ym': f"{today.year:04d}-{today.month:02d}",
        'status_contrato_choices': StatusContrato.choices,
        'tipo_empenho_choices': TipoEmpenhoContrato.choices,
        'status_empenho_choices': StatusEmpenhoContrato.choices,
    }
    return render(request, 'core/contrato_form.html', context)


@login_required
@gestao_contratual_required
def gestao_contratual_view(request):
    """
    Módulo VI: Gestão Contratual do SEAMI.
    Centraliza:
      1. Controle de Contratos & Faturas (objeto, nº do contrato, nº processo SEI,
         valor mensal, valor anual, nº do empenho e gestão de faturas).
      2. Convênios & Órgãos (realocado da Central Administrativa — Órgão Central,
         Órgãos Conveniados, Itens em Cumprimento de Acordo e Patrimônio).
    """
    today = timezone.localdate()
    subtab = request.GET.get('tab', 'contratos').strip().lower()
    if subtab not in ['contratos', 'convenios']:
        subtab = 'contratos'

    # =========================================================================
    # 1. CONTRATOS & FATURAS
    # =========================================================================
    q_contrato = request.GET.get('q_contrato', '').strip()
    status_contrato = request.GET.get('status_contrato', 'all').strip().lower()

    contratos_qs = Contrato.objects.all().prefetch_related('faturas', 'anexos', 'empenhos').order_by('-criado_em', 'numero_contrato')
    if q_contrato:
        contratos_qs = contratos_qs.filter(
            Q(numero_contrato__icontains=q_contrato) |
            Q(numero_processo_sei__icontains=q_contrato) |
            Q(objeto__icontains=q_contrato) |
            Q(empresa_contratada__icontains=q_contrato) |
            Q(numero_empenho__icontains=q_contrato) |
            Q(empenhos__numero_empenho__icontains=q_contrato) |
            Q(observacoes__icontains=q_contrato)
        ).distinct()
    if status_contrato in [c[0] for c in StatusContrato.choices]:
        contratos_qs = contratos_qs.filter(status=status_contrato)

    all_contratos = list(Contrato.objects.all().prefetch_related('faturas', 'empenhos'))
    total_contratos_geral = len(all_contratos)

    # Coleta todos os anos cobertos pelos contratos cadastrados (para o seletor de ano)
    anos_set_global = {today.year}
    for c_yr in all_contratos:
        if c_yr.data_inicio and c_yr.data_fim:
            for y_i in range(c_yr.data_inicio.year, min(c_yr.data_fim.year, c_yr.data_inicio.year + 15) + 1):
                anos_set_global.add(y_i)
        elif c_yr.data_inicio:
            anos_set_global.add(c_yr.data_inicio.year)
        for f_yr in c_yr.faturas.all():
            ym_fy = parse_competencia_ym(f_yr.competencia)
            if ym_fy and ym_fy[:4].isdigit():
                anos_set_global.add(int(ym_fy[:4]))
        for e_yr in c_yr.empenhos.all():
            ci_ey = parse_competencia_ym(e_yr.competencia_inicio)
            cf_ey = parse_competencia_ym(e_yr.competencia_fim) or ci_ey
            if ci_ey and ci_ey[:4].isdigit():
                anos_set_global.add(int(ci_ey[:4]))
            if cf_ey and cf_ey[:4].isdigit():
                anos_set_global.add(int(cf_ey[:4]))
    anos_disponiveis = sorted(anos_set_global)

    filtro_periodo = parse_filtro_periodo_contratos(
        request,
        today=today,
        anos_disponiveis=anos_disponiveis,
    )
    ym_ini_f = filtro_periodo['ym_inicio']
    ym_fim_f = filtro_periodo['ym_fim']

    contratos_vigentes_periodo = []
    soma_mensal_vigente = Decimal('0.00')
    soma_previsto_periodo = Decimal('0.00')
    total_faturas_geral = 0
    total_faturas_pagas = 0
    total_faturas_pendentes = 0
    soma_faturas_pagas = Decimal('0.00')
    soma_faturas_pendentes = Decimal('0.00')
    soma_ja_pago_global = Decimal('0.00')
    soma_falta_global = Decimal('0.00')
    soma_empenhado_global = Decimal('0.00')
    alertas_empenhos_globais = []

    for c_all in all_contratos:
        fin_all = calcular_resumo_financeiro_contrato(c_all, today=today, ym_inicio=ym_ini_f, ym_fim=ym_fim_f)
        if c_all.status in (StatusContrato.VIGENTE, StatusContrato.EM_RENOVACAO) and fin_all['vigente_no_periodo']:
            contratos_vigentes_periodo.append(c_all)
            soma_mensal_vigente += (c_all.valor_mensal or Decimal('0.00'))
            soma_previsto_periodo += fin_all['valor_total_contrato']
            soma_ja_pago_global += fin_all['valor_ja_pago']
            soma_falta_global += fin_all['valor_falta_finalizar']
            soma_empenhado_global += fin_all['total_empenhado']
            if fin_all['tem_alerta']:
                alertas_empenhos_globais.append({
                    'contrato_id': c_all.id,
                    'numero_contrato': c_all.numero_contrato,
                    'empresa': c_all.empresa_contratada or c_all.objeto[:45],
                    'tem_alerta_mes_atual': fin_all['tem_alerta_mes_atual'],
                    'meses_alerta': fin_all['meses_alerta'],
                    'total_alertas': fin_all['total_alertas'],
                })
        for f_all in c_all.faturas.all():
            ym_fa = parse_competencia_ym(f_all.competencia)
            if (ym_ini_f or ym_fim_f) and ym_fa:
                if (ym_ini_f and ym_fa < ym_ini_f) or (ym_fim_f and ym_fa > ym_fim_f):
                    continue
            total_faturas_geral += 1
            if f_all.status == StatusFaturaContrato.PAGA:
                total_faturas_pagas += 1
                soma_faturas_pagas += (f_all.valor or Decimal('0.00'))
            else:
                total_faturas_pendentes += 1
                soma_faturas_pendentes += (f_all.valor or Decimal('0.00'))

    contratos_cards_all = [
        montar_dados_contrato(c, today=today, ym_inicio=ym_ini_f, ym_fim=ym_fim_f)
        for c in contratos_qs
    ]
    if filtro_periodo['is_filtrado']:
        contratos_cards = [x for x in contratos_cards_all if x['vigente_no_periodo']]
    else:
        contratos_cards = contratos_cards_all

    contratos_report_data = [
        {
            'id': x['id'],
            'numero_contrato': x['numero_contrato'],
            'numero_processo_sei': x['numero_processo_sei'],
            'objeto': x['objeto'],
            'empresa_contratada': x['empresa_contratada'],
            'valor_mensal': x['valor_mensal'],
            'valor_mensal_fmt': x['valor_mensal_fmt'],
            'valor_anual': x['valor_anual'],
            'valor_anual_fmt': x['valor_anual_fmt'],
            'numero_empenho': x['numero_empenho'],
            'data_inicio': x['data_inicio'],
            'data_fim': x['data_fim'],
            'status': x['status'],
            'status_display': x['status_display'],
            'observacoes': x['observacoes'],
            'faturas': x['faturas'],
            'total_faturas': x['total_faturas'],
            'faturas_pagas': x['faturas_pagas'],
            'soma_faturas_fmt': x['soma_faturas_fmt'],
        }
        for x in contratos_cards
    ]

    # =========================================================================
    # 2. CONVÊNIOS & ÓRGÃOS (REALOCADO DA CENTRAL ADMINISTRATIVA)
    # =========================================================================
    total_alunos_ativos = Aluno.objects.ativos().count()
    orgaos_busca = request.GET.get('q_orgao', '').strip()
    orgaos_status = request.GET.get('status_orgao', 'all').strip()

    orgaos_qs = Orgao.objects.all().prefetch_related('itens_acordo').order_by('-is_central', 'nome')
    if orgaos_busca:
        orgaos_qs = orgaos_qs.filter(
            Q(nome__icontains=orgaos_busca) |
            Q(sigla__icontains=orgaos_busca) |
            Q(descricao__icontains=orgaos_busca)
        )
    if orgaos_status == 'ativos':
        orgaos_qs = orgaos_qs.filter(ativo=True)
    elif orgaos_status == 'inativos':
        orgaos_qs = orgaos_qs.filter(ativo=False)

    orgaos_cards = []
    for org in orgaos_qs:
        alunos_orgao_count = Aluno.objects.ativos().filter(orgao=org).count()
        pais_orgao_count = Aluno.objects.ativos().filter(
            Q(orgao_responsavel=org) | Q(orgao_responsavel_2=org)
        ).count()
        pct_orgao = round((alunos_orgao_count / total_alunos_ativos * 100), 1) if total_alunos_ativos > 0 else 0

        itens_acordo_objs = list(org.itens_acordo.all().order_by('id'))
        itens_acordo_list = [
            {
                'id': item.id,
                'descricao': item.descricao,
                'quantidade': item.quantidade or '',
                'status': item.status,
                'status_display': item.get_status_display(),
                'numero_patrimonio': item.numero_patrimonio or '',
                'data_recebimento': item.data_recebimento.strftime('%d/%m/%Y') if item.data_recebimento else '',
            }
            for item in itens_acordo_objs
        ]
        total_itens_acordo = len(itens_acordo_list)
        total_acordo_recebidos = sum(1 for x in itens_acordo_list if x['status'] == StatusRecebimentoAcordo.RECEBIDO)
        total_acordo_aguardando = total_itens_acordo - total_acordo_recebidos

        orgaos_cards.append({
            'obj': org,
            'id': org.id,
            'nome': org.nome,
            'sigla': org.sigla or org.nome,
            'sigla_raw': org.sigla or '',
            'descricao': org.descricao or '',
            'is_central': org.is_central,
            'tipo_vinculo': org.tipo_vinculo_label,
            'ativo': org.ativo,
            'count_alunos': alunos_orgao_count,
            'count_pais': pais_orgao_count,
            'pct_alunos': pct_orgao,
            'itens_acordo': itens_acordo_list,
            'itens_acordo_json': json.dumps(itens_acordo_list),
            'total_itens_acordo': total_itens_acordo,
            'total_acordo_recebidos': total_acordo_recebidos,
            'total_acordo_aguardando': total_acordo_aguardando,
        })

    orgaos_report_data = [
        {
            'id': c['id'],
            'nome': c['nome'],
            'sigla': c['sigla'],
            'sigla_raw': c['sigla_raw'],
            'descricao': c['descricao'],
            'is_central': c['is_central'],
            'tipo_vinculo': c['tipo_vinculo'],
            'ativo': c['ativo'],
            'count_alunos': c['count_alunos'],
            'count_pais': c['count_pais'],
            'pct_alunos': c['pct_alunos'],
            'itens_acordo': c['itens_acordo'],
            'total_itens_acordo': c['total_itens_acordo'],
            'total_acordo_recebidos': c['total_acordo_recebidos'],
            'total_acordo_aguardando': c['total_acordo_aguardando'],
        }
        for c in orgaos_cards
    ]

    context = {
        'active_tab': 'gestao_contratual',
        'active_module': subtab,
        'subtab': subtab,
        'today': today.isoformat(),
        'filtro_periodo': filtro_periodo,
        'anos_disponiveis': anos_disponiveis,
        'q_contrato': q_contrato,
        'status_contrato': status_contrato,
        'status_contrato_choices': StatusContrato.choices,
        'status_fatura_choices': StatusFaturaContrato.choices,
        'tipo_empenho_choices': TipoEmpenhoContrato.choices,
        'status_empenho_choices': StatusEmpenhoContrato.choices,
        'today_ym': f"{today.year:04d}-{today.month:02d}",
        'today_month_label': f"{MONTH_ABBREV_PT[today.month]}/{today.year}",
        'contratos_cards': contratos_cards,
        'contratos_report_json': json.dumps(contratos_report_data),
        'alertas_empenhos_globais': alertas_empenhos_globais,
        'contratos_metrics': {
            'total_contratos': total_contratos_geral,
            'total_vigentes': len(contratos_vigentes_periodo),
            'soma_mensal_fmt': format_brl(soma_mensal_vigente),
            'soma_anual_fmt': format_brl(soma_previsto_periodo),
            'soma_empenhado_fmt': format_brl(soma_empenhado_global),
            'soma_ja_pago_fmt': format_brl(soma_ja_pago_global),
            'soma_falta_finalizar_fmt': format_brl(soma_falta_global),
            'total_alertas_contratos': len(alertas_empenhos_globais),
            'total_faturas': total_faturas_geral,
            'faturas_pagas': total_faturas_pagas,
            'faturas_pendentes': total_faturas_pendentes,
            'soma_faturas_pagas_fmt': format_brl(soma_faturas_pagas),
            'soma_faturas_pendentes_fmt': format_brl(soma_faturas_pendentes),
        },
        'orgaos_cards': orgaos_cards,
        'orgaos_report_json': json.dumps(orgaos_report_data),
        'orgaos_busca': orgaos_busca,
        'orgaos_status': orgaos_status,
        'total_orgaos_geral': Orgao.objects.count(),
    }
    return render(request, 'core/gestao_contratual.html', context)


@login_required
@gestao_contratual_required
@require_POST
def salvar_contrato_api(request):
    """Cria ou edita um Contrato via multipart/form-data (com múltiplos anexos) ou JSON."""
    try:
        if request.content_type and 'application/json' in request.content_type:
            data = json.loads(request.body or '{}')
            arquivos_anexos = []
        else:
            data = request.POST
            arquivos_anexos = request.FILES.getlist('anexos')

        contrato_id = data.get('contrato_id')
        numero_contrato = (data.get('numero_contrato') or '').strip()
        numero_processo_sei = (data.get('numero_processo_sei') or '').strip()
        objeto = (data.get('objeto') or '').strip()
        empresa_contratada = (data.get('empresa_contratada') or '').strip()
        valor_mensal = parse_decimal_brl(data.get('valor_mensal'))
        valor_anual_raw = data.get('valor_anual')
        if valor_anual_raw in (None, ''):
            valor_anual = (valor_mensal * Decimal('12')).quantize(Decimal('0.01'))
        else:
            valor_anual = parse_decimal_brl(valor_anual_raw)
        numero_empenho = (data.get('numero_empenho') or '').strip()
        data_inicio = parse_optional_date(data.get('data_inicio'))
        data_fim = parse_optional_date(data.get('data_fim'))
        status = (data.get('status') or StatusContrato.VIGENTE).strip()
        if status not in [c[0] for c in StatusContrato.choices]:
            status = StatusContrato.VIGENTE
        observacoes = (data.get('observacoes') or '').strip()

        if not numero_contrato or not objeto:
            return JsonResponse({'success': False, 'error': 'Nº do Contrato e Objeto são obrigatórios.'}, status=400)

        if contrato_id and str(contrato_id).isdigit():
            contrato = get_object_or_404(Contrato, id=int(contrato_id))
            contrato.numero_contrato = numero_contrato
            contrato.numero_processo_sei = numero_processo_sei
            contrato.objeto = objeto
            contrato.empresa_contratada = empresa_contratada
            contrato.valor_mensal = valor_mensal
            contrato.valor_anual = valor_anual
            contrato.numero_empenho = numero_empenho
            contrato.data_inicio = data_inicio
            contrato.data_fim = data_fim
            contrato.status = status
            contrato.observacoes = observacoes
            contrato.save()
            msg = f'Contrato "{contrato.numero_contrato}" atualizado com sucesso!'
        else:
            contrato = Contrato.objects.create(
                numero_contrato=numero_contrato,
                numero_processo_sei=numero_processo_sei,
                objeto=objeto,
                empresa_contratada=empresa_contratada,
                valor_mensal=valor_mensal,
                valor_anual=valor_anual,
                numero_empenho=numero_empenho,
                data_inicio=data_inicio,
                data_fim=data_fim,
                status=status,
                observacoes=observacoes,
                registrado_por=request.user,
            )
            msg = f'Contrato "{contrato.numero_contrato}" cadastrado com sucesso!'

        for arq in arquivos_anexos:
            if arq:
                AnexoContrato.objects.create(
                    contrato=contrato,
                    arquivo=arq,
                    nome_arquivo=getattr(arq, 'name', '')[:255],
                )

        # Sincroniza múltiplos empenhos enviados no formulário do contrato (opcional)
        empenhos_raw = data.get('empenhos_json')
        if empenhos_raw is not None:
            try:
                empenhos_payload = json.loads(empenhos_raw) if isinstance(empenhos_raw, str) else empenhos_raw
            except (ValueError, TypeError):
                empenhos_payload = None

            if isinstance(empenhos_payload, list):
                ids_mantidos = []
                for emp_item in empenhos_payload:
                    num_e = (emp_item.get('numero_empenho') or '').strip()
                    if not num_e:
                        continue
                    emp_id = emp_item.get('id')
                    tipo_e = (emp_item.get('tipo') or TipoEmpenhoContrato.MENSAL).strip()
                    if tipo_e not in [c[0] for c in TipoEmpenhoContrato.choices]:
                        tipo_e = TipoEmpenhoContrato.MENSAL
                    comp_ini = parse_competencia_ym(emp_item.get('competencia_inicio'))
                    comp_fim = parse_competencia_ym(emp_item.get('competencia_fim')) or comp_ini
                    val_emp = parse_decimal_brl(emp_item.get('valor_empenhado'))
                    num_proc_e = (emp_item.get('numero_processo') or contrato.numero_processo_sei or '').strip()
                    status_e = (emp_item.get('status') or StatusEmpenhoContrato.PENDENTE).strip()
                    if status_e not in [c[0] for c in StatusEmpenhoContrato.choices]:
                        status_e = StatusEmpenhoContrato.PENDENTE
                    val_liq = parse_decimal_brl(emp_item.get('valor_liquidado'))
                    if status_e in (StatusEmpenhoContrato.PAGO, StatusEmpenhoContrato.PARCIAL) and val_liq <= 0:
                        val_liq = val_emp
                    elif status_e == StatusEmpenhoContrato.PENDENTE:
                        val_liq = Decimal('0.00')
                    dt_pag = parse_optional_date(emp_item.get('data_pagamento'))
                    if status_e in (StatusEmpenhoContrato.PAGO, StatusEmpenhoContrato.PARCIAL) and not dt_pag:
                        dt_pag = timezone.localdate()
                    obs_e = (emp_item.get('observacao') or '').strip()

                    if emp_id and str(emp_id).isdigit():
                        emp_obj = EmpenhoContrato.objects.filter(id=int(emp_id), contrato=contrato).first()
                        if emp_obj:
                            emp_obj.numero_empenho = num_e
                            emp_obj.numero_processo = num_proc_e
                            emp_obj.tipo = tipo_e
                            emp_obj.competencia_inicio = comp_ini
                            emp_obj.competencia_fim = comp_fim
                            emp_obj.valor_empenhado = val_emp
                            emp_obj.valor_liquidado = val_liq
                            emp_obj.status = status_e
                            emp_obj.data_pagamento = dt_pag
                            emp_obj.observacao = obs_e
                            emp_obj.save()
                            ids_mantidos.append(emp_obj.id)
                            continue
                    novo_emp = EmpenhoContrato.objects.create(
                        contrato=contrato,
                        numero_empenho=num_e,
                        numero_processo=num_proc_e,
                        tipo=tipo_e,
                        competencia_inicio=comp_ini,
                        competencia_fim=comp_fim,
                        valor_empenhado=val_emp,
                        valor_liquidado=val_liq,
                        status=status_e,
                        data_pagamento=dt_pag,
                        observacao=obs_e,
                    )
                    ids_mantidos.append(novo_emp.id)

                contrato.empenhos.exclude(id__in=ids_mantidos).delete()
                # Mantém numero_empenho principal do contrato sincronizado se estava vazio
                if not contrato.numero_empenho and ids_mantidos:
                    primeiro = contrato.empenhos.order_by('competencia_inicio', 'id').first()
                    if primeiro:
                        contrato.numero_empenho = primeiro.numero_empenho
                        contrato.save(update_fields=['numero_empenho'])

        messages.success(request, msg)
        return JsonResponse({
            'success': True,
            'message': msg,
            'contrato_id': contrato.id,
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Erro ao salvar contrato: {str(e)}'}, status=500)


def _sanitize_zip_part(text, fallback='arquivo'):
    """Remove caracteres inválidos para nomes de arquivo em ZIP (Windows/macOS/Linux)."""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n]+', '_', (text or '').strip())
    cleaned = re.sub(r'\s+', ' ', cleaned).strip(' ._')
    return cleaned or fallback


def _unique_arcname(used_names, folder, filename):
    """Garante caminho único dentro do ZIP evitando colisões de nomes iguais."""
    base_name = _sanitize_zip_part(filename, fallback='anexo')
    stem, ext = os.path.splitext(base_name)
    candidate = f"{folder}/{base_name}" if folder else base_name
    counter = 2
    while candidate.lower() in used_names:
        candidate = f"{folder}/{stem}_{counter}{ext}" if folder else f"{stem}_{counter}{ext}"
        counter += 1
    used_names.add(candidate.lower())
    return candidate


@login_required
@gestao_contratual_required
def baixar_anexos_contrato_zip(request, contrato_id):
    """
    Compacta e faz download em um único arquivo .zip de todos os anexos
    relacionados ao contrato (Anexos do Contrato + Documentos/NFs das Faturas).
    """
    contrato = get_object_or_404(
        Contrato.objects.prefetch_related('anexos', 'faturas'),
        id=contrato_id
    )

    buffer = io.BytesIO()
    used_names = set()
    arquivos_adicionados = 0

    with zipfile.ZipFile(buffer, 'w', compression=zipfile.ZIP_DEFLATED) as zf:
        # 1. Anexos diretos do contrato (termo, aditivos, empenhos, certidões)
        for anx in contrato.anexos.all().order_by('criado_em', 'id'):
            if not anx.arquivo or not anx.arquivo.name:
                continue
            try:
                raw_name = anx.nome_arquivo or os.path.basename(anx.arquivo.name)
                # Preserva extensão original se nome_arquivo não tiver extensão
                if not os.path.splitext(raw_name)[1]:
                    orig_ext = os.path.splitext(anx.arquivo.name)[1]
                    if orig_ext:
                        raw_name = f"{raw_name}{orig_ext}"
                arcname = _unique_arcname(used_names, 'Anexos_Contrato', raw_name)
                with anx.arquivo.open('rb') as f:
                    zf.writestr(arcname, f.read())
                arquivos_adicionados += 1
            except Exception:
                continue

        # 2. Documentos / Notas Fiscais anexadas às faturas do contrato
        for fat in contrato.faturas.exclude(documento='').exclude(documento__isnull=True).order_by('competencia', 'id'):
            if not fat.documento or not fat.documento.name:
                continue
            try:
                orig_base = os.path.basename(fat.documento.name)
                comp_safe = _sanitize_zip_part(fat.competencia, fallback='sem_comp')
                nf_safe = _sanitize_zip_part(fat.numero_fatura, fallback=f'fatura_{fat.id}')
                prefix = f"{comp_safe}_{nf_safe}_"
                fname = orig_base if orig_base.lower().startswith(prefix.lower()) else f"{prefix}{orig_base}"
                arcname = _unique_arcname(used_names, 'Faturas_NF', fname)
                with fat.documento.open('rb') as f:
                    zf.writestr(arcname, f.read())
                arquivos_adicionados += 1
            except Exception:
                continue

    if arquivos_adicionados == 0:
        messages.warning(
            request,
            f'O contrato "{contrato.numero_contrato}" não possui anexos disponíveis para download em ZIP.'
        )
        return redirect('core:contrato_detalhe', contrato_id=contrato.id)

    buffer.seek(0)
    num_safe = _sanitize_zip_part(contrato.numero_contrato, fallback=str(contrato.id)).replace(' ', '_')
    zip_filename = f"Anexos_Contrato_{num_safe}.zip"

    response = HttpResponse(buffer.getvalue(), content_type='application/zip')
    response['Content-Disposition'] = f'attachment; filename="{zip_filename}"'
    response['Content-Length'] = str(buffer.getbuffer().nbytes)
    return response


@login_required
@gestao_contratual_required
@require_POST
def excluir_anexo_contrato_api(request, anexo_id):
    """Remove um documento anexo vinculado a um Contrato."""
    try:
        anexo = get_object_or_404(AnexoContrato, id=anexo_id)
        nome = anexo.nome_arquivo or 'Anexo'
        anexo.delete()
        return JsonResponse({'success': True, 'message': f'Anexo "{nome}" removido com sucesso.'})
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Erro ao remover anexo: {str(e)}'}, status=500)


@login_required
@gestao_contratual_required
@require_POST
def excluir_contrato_api(request, contrato_id):
    """Exclui um Contrato e suas faturas vinculadas."""
    try:
        contrato = get_object_or_404(Contrato, id=contrato_id)
        num = contrato.numero_contrato
        contrato.delete()
        msg = f'Contrato "{num}" excluído com sucesso.'
        messages.success(request, msg)
        return JsonResponse({'success': True, 'message': msg})
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Erro ao excluir contrato: {str(e)}'}, status=500)


def validar_limites_fatura(contrato, valor_fatura, status_fatura, empenhos_vinculados_limpos, fatura_excluir_id=None, competencia=''):
    """
    Valida automaticamente os limites financeiros antes de salvar ou alterar situação de fatura:
    1. Valor da fatura > 0;
    2. Valor da fatura e soma das faturas da mesma competência <= valor mensal do contrato;
    3. Valor da fatura e soma das faturas pagas + esta fatura <= valor total do contrato;
    4. Soma dos valores rateados entre empenhos <= valor da fatura;
    5. Nenhum empenho existente pode ser utilizado além do seu saldo disponível.
    Faturas glosadas/contestadas não ocupam nem são bloqueadas pelo teto.
    Retorna string de erro ou None se tudo estiver válido.
    """
    val_fat = Decimal(valor_fatura or 0).quantize(Decimal('0.01'))
    if val_fat <= Decimal('0.00'):
        return 'Informe um valor de fatura maior que zero.'

    if status_fatura == StatusFaturaContrato.GLOSADA:
        return None

    tol = Decimal('0.01')
    fin_c = calcular_resumo_financeiro_contrato(contrato)
    val_total_contrato = Decimal(fin_c.get('valor_total_contrato') or 0).quantize(Decimal('0.01'))

    # 1. Validação do teto mensal (por competência)
    valor_mensal_ref = Decimal(contrato.valor_mensal or 0).quantize(Decimal('0.01'))
    if valor_mensal_ref <= Decimal('0.00') and contrato.valor_anual and contrato.valor_anual > 0:
        valor_mensal_ref = (Decimal(contrato.valor_anual) / Decimal('12')).quantize(Decimal('0.01'))

    if valor_mensal_ref > Decimal('0.00'):
        if val_fat > valor_mensal_ref + tol:
            return (
                f'O valor da fatura ({format_brl(val_fat)}) não pode ser maior que o valor mensal '
                f'do contrato ({format_brl(valor_mensal_ref)}).'
            )
        comp_raw = (competencia or '').strip()
        comp_key = parse_competencia_ym(comp_raw) or comp_raw.lower()
        if comp_key:
            if not fatura_excluir_id and comp_key in _normalizar_competencias_encerradas(contrato):
                return (
                    f'A competência {comp_raw or comp_key} já foi finalizada manualmente como paga. '
                    f'Reabra o mês caso precise lançar novas faturas.'
                )
            outras_ativas_qs = contrato.faturas.exclude(status=StatusFaturaContrato.GLOSADA)
            if fatura_excluir_id and str(fatura_excluir_id).isdigit():
                outras_ativas_qs = outras_ativas_qs.exclude(id=int(fatura_excluir_id))
            soma_outras_mes = Decimal('0.00')
            for f_m in outras_ativas_qs:
                f_comp_key = parse_competencia_ym(f_m.competencia) or (f_m.competencia or '').strip().lower()
                if f_comp_key == comp_key:
                    soma_outras_mes += Decimal(f_m.valor or 0)
            saldo_mes_disp = max(Decimal('0.00'), valor_mensal_ref - soma_outras_mes)
            if soma_outras_mes + val_fat > valor_mensal_ref + tol:
                return (
                    f'O valor desta fatura ({format_brl(val_fat)}) ultrapassa o valor mensal do contrato '
                    f'({format_brl(valor_mensal_ref)}) para a competência {comp_raw or comp_key}. '
                    f'Já lançado no mês: {format_brl(soma_outras_mes)} · Saldo disponível no mês: {format_brl(saldo_mes_disp)}.'
                )

    outras_pagas_qs = contrato.faturas.filter(status=StatusFaturaContrato.PAGA)
    if fatura_excluir_id and str(fatura_excluir_id).isdigit():
        outras_pagas_qs = outras_pagas_qs.exclude(id=int(fatura_excluir_id))
    outras_pagas_list = list(outras_pagas_qs)

    if val_total_contrato > Decimal('0.00'):
        if val_fat > val_total_contrato + tol:
            return (
                f'O valor da fatura ({format_brl(val_fat)}) não pode ser maior que o valor total '
                f'do contrato ({format_brl(val_total_contrato)}).'
            )
        soma_outras_pagas = sum((Decimal(f.valor or 0) for f in outras_pagas_list), Decimal('0.00'))
        saldo_contrato_disp = max(Decimal('0.00'), val_total_contrato - soma_outras_pagas)
        if soma_outras_pagas + val_fat > val_total_contrato + tol:
            return (
                f'O pagamento/lançamento ({format_brl(val_fat)}) ultrapassa o saldo disponível do contrato '
                f'({format_brl(saldo_contrato_disp)} de {format_brl(val_total_contrato)} · Já pago: {format_brl(soma_outras_pagas)}).'
            )

    if empenhos_vinculados_limpos:
        soma_expl = sum(
            (Decimal(str(x['valor'])).quantize(Decimal('0.01')) for x in empenhos_vinculados_limpos if x.get('valor')),
            Decimal('0.00')
        )
        if soma_expl > val_fat + tol:
            return (
                f'A soma dos valores alocados nos empenhos ({format_brl(soma_expl)}) não pode ser maior '
                f'que o valor total da fatura ({format_brl(val_fat)}).'
            )

        # Soma teto disponível por número de empenho já cadastrado no contrato
        total_empenhado_por_num = {}
        nome_orig_por_num = {}
        for emp_obj in contrato.empenhos.all():
            k = (emp_obj.numero_empenho or '').strip().upper()
            if not k:
                continue
            total_empenhado_por_num[k] = total_empenhado_por_num.get(k, Decimal('0.00')) + Decimal(emp_obj.valor_empenhado or 0)
            nome_orig_por_num.setdefault(k, emp_obj.numero_empenho.strip())

        if total_empenhado_por_num:
            # Calcula o quanto já foi consumido por OUTRAS faturas pagas em cada empenho
            usado_por_num = {}
            for f_p in outras_pagas_list:
                v_fp = Decimal(f_p.valor or 0)
                vincs_fp = normalizar_empenhos_fatura(f_p)
                if not vincs_fp or v_fp <= 0:
                    continue
                s_fp = sum((Decimal(str(x['valor'])) for x in vincs_fp if x.get('valor')), Decimal('0.00'))
                if s_fp > 0:
                    for x in vincs_fp:
                        k = x['numero_empenho'].strip().upper()
                        if x.get('valor'):
                            usado_por_num[k] = usado_por_num.get(k, Decimal('0.00')) + Decimal(str(x['valor'])).quantize(Decimal('0.01'))
                else:
                    n_fp = len(vincs_fp)
                    base_fp = (v_fp / Decimal(n_fp)).quantize(Decimal('0.01'))
                    ac_fp = Decimal('0.00')
                    for idx_fp, x in enumerate(vincs_fp):
                        k = x['numero_empenho'].strip().upper()
                        add_fp = (v_fp - ac_fp) if idx_fp == (n_fp - 1) else base_fp
                        ac_fp += add_fp
                        usado_por_num[k] = usado_por_num.get(k, Decimal('0.00')) + add_fp

            # Calcula quanto ESTA fatura pretende utilizar de cada empenho
            novo_uso_por_num = {}
            sem_valor_itens = [x for x in empenhos_vinculados_limpos if not x.get('valor')]
            com_valor_itens = [x for x in empenhos_vinculados_limpos if x.get('valor')]
            for x in com_valor_itens:
                k = x['numero_empenho'].strip().upper()
                novo_uso_por_num[k] = novo_uso_por_num.get(k, Decimal('0.00')) + Decimal(str(x['valor'])).quantize(Decimal('0.01'))
            if sem_valor_itens:
                restante_dist = max(Decimal('0.00'), val_fat - soma_expl)
                n_sem = len(sem_valor_itens)
                base_sem = (restante_dist / Decimal(n_sem)).quantize(Decimal('0.01'))
                ac_sem = Decimal('0.00')
                for idx_s, x in enumerate(sem_valor_itens):
                    k = x['numero_empenho'].strip().upper()
                    add_s = (restante_dist - ac_sem) if idx_s == (n_sem - 1) else base_sem
                    ac_sem += add_s
                    novo_uso_por_num[k] = novo_uso_por_num.get(k, Decimal('0.00')) + add_s

            for k_num, val_alocar in novo_uso_por_num.items():
                if k_num not in total_empenhado_por_num:
                    continue
                teto = total_empenhado_por_num[k_num]
                ja_usado = usado_por_num.get(k_num, Decimal('0.00'))
                disp = max(Decimal('0.00'), teto - ja_usado)
                if val_alocar > disp + tol:
                    rotulo = nome_orig_por_num.get(k_num, k_num)
                    return (
                        f'Saldo insuficiente no empenho "{rotulo}": valor a utilizar ({format_brl(val_alocar)}) '
                        f'excede o saldo disponível ({format_brl(disp)} de {format_brl(teto)} · Já utilizado: {format_brl(ja_usado)}). '
                        f'Vincule um segundo empenho ou ajuste o valor.'
                    )

    return None


@login_required
@gestao_contratual_required
@require_POST
def salvar_fatura_contrato_api(request, contrato_id):
    """Cria ou atualiza uma Fatura vinculada a um Contrato (suporta JSON e multipart com anexo)."""
    try:
        contrato = get_object_or_404(Contrato, id=contrato_id)
        if request.content_type and 'application/json' in request.content_type:
            data = json.loads(request.body or '{}')
            documento = None
        else:
            data = request.POST
            documento = request.FILES.get('documento')

        fatura_id = data.get('fatura_id')
        competencia = (data.get('competencia') or '').strip()
        numero_fatura = (data.get('numero_fatura') or '').strip()
        numero_processo = (data.get('numero_processo') or '').strip() or (contrato.numero_processo_sei or '')
        numero_empenho_str = (data.get('numero_empenho') or '').strip()
        cadastrar_novos_empenhos = str(data.get('cadastrar_novos_empenhos', '1')).strip().lower() in ('1', 'true', 'on', 'sim')

        # Suporte a 1 nota vinculada a 2 ou mais empenhos (empenhos_vinculados)
        empenhos_vinc_raw = data.get('empenhos_vinculados')
        if isinstance(empenhos_vinc_raw, str):
            try:
                empenhos_vinc_parsed = json.loads(empenhos_vinc_raw)
            except (ValueError, TypeError):
                empenhos_vinc_parsed = []
        elif isinstance(empenhos_vinc_raw, list):
            empenhos_vinc_parsed = empenhos_vinc_raw
        else:
            empenhos_vinc_parsed = []

        empenhos_vinculados_limpos = []
        for item_ev in empenhos_vinc_parsed:
            if not isinstance(item_ev, dict):
                continue
            num_ev = str(item_ev.get('numero_empenho') or '').strip()
            if not num_ev:
                continue
            val_ev_raw = item_ev.get('valor')
            val_ev_num = None
            if val_ev_raw not in (None, ''):
                d_ev = parse_decimal_brl(val_ev_raw, default=Decimal('0.00'))
                if d_ev > 0:
                    val_ev_num = float(d_ev)
            empenhos_vinculados_limpos.append({
                'numero_empenho': num_ev,
                'valor': val_ev_num,
            })

        if empenhos_vinculados_limpos:
            numero_empenho = ' + '.join(x['numero_empenho'] for x in empenhos_vinculados_limpos)[:300]
        elif numero_empenho_str:
            partes_ne = [p.strip() for p in re.split(r'[+,;]+', numero_empenho_str) if p.strip()]
            empenhos_vinculados_limpos = [{'numero_empenho': p, 'valor': None} for p in partes_ne]
            numero_empenho = ' + '.join(partes_ne)[:300]
        else:
            numero_empenho = ''

        valor = parse_decimal_brl(data.get('valor'))
        data_emissao = parse_optional_date(data.get('data_emissao'))
        data_vencimento = parse_optional_date(data.get('data_vencimento'))
        data_pagamento = parse_optional_date(data.get('data_pagamento'))
        status = (data.get('status') or StatusFaturaContrato.PENDENTE).strip()
        if status not in [c[0] for c in StatusFaturaContrato.choices]:
            status = StatusFaturaContrato.PENDENTE
        if status == StatusFaturaContrato.PAGA and not data_pagamento:
            data_pagamento = timezone.localdate()
        observacao = (data.get('observacao') or '').strip()

        if not competencia or not numero_fatura:
            return JsonResponse({'success': False, 'error': 'Competência e Nº da Fatura são obrigatórios.'}, status=400)

        erro_limite = validar_limites_fatura(
            contrato=contrato,
            valor_fatura=valor,
            status_fatura=status,
            empenhos_vinculados_limpos=empenhos_vinculados_limpos,
            fatura_excluir_id=fatura_id if (fatura_id and str(fatura_id).isdigit()) else None,
            competencia=competencia,
        )
        if erro_limite:
            return JsonResponse({'success': False, 'error': erro_limite}, status=400)

        with transaction.atomic():
            if fatura_id and str(fatura_id).isdigit():
                fatura = get_object_or_404(FaturaContrato, id=int(fatura_id), contrato=contrato)
                fatura.competencia = competencia
                fatura.numero_fatura = numero_fatura
                fatura.numero_processo = numero_processo
                fatura.numero_empenho = numero_empenho
                fatura.empenhos_vinculados = empenhos_vinculados_limpos
                fatura.valor = valor
                fatura.data_emissao = data_emissao
                fatura.data_vencimento = data_vencimento
                fatura.data_pagamento = data_pagamento
                fatura.status = status
                fatura.observacao = observacao
                if documento:
                    fatura.documento = documento
                fatura.save()
                msg = f'Fatura "{fatura.numero_fatura}" ({fatura.competencia}) atualizada com sucesso!'
            else:
                fatura = FaturaContrato.objects.create(
                    contrato=contrato,
                    competencia=competencia,
                    numero_fatura=numero_fatura,
                    numero_processo=numero_processo,
                    numero_empenho=numero_empenho,
                    empenhos_vinculados=empenhos_vinculados_limpos,
                    valor=valor,
                    data_emissao=data_emissao,
                    data_vencimento=data_vencimento,
                    data_pagamento=data_pagamento,
                    status=status,
                    observacao=observacao,
                    documento=documento,
                )
                msg = f'Fatura "{fatura.numero_fatura}" ({fatura.competencia}) registrada no contrato {contrato.numero_contrato}!'

            # Se novos números de empenho foram informados na fatura e ainda não existem no contrato, cadastra-os automaticamente
            if cadastrar_novos_empenhos and empenhos_vinculados_limpos:
                existentes_upper = set(
                    n.strip().upper()
                    for n in contrato.empenhos.values_list('numero_empenho', flat=True)
                    if n
                )
                comp_ym = parse_competencia_ym(competencia)
                qtd_ev = len(empenhos_vinculados_limpos)
                val_contrato_ref = Decimal(contrato.valor_anual or 0) or (Decimal(contrato.valor_mensal or 0) * Decimal('12'))
                for ev in empenhos_vinculados_limpos:
                    num_ev = ev['numero_empenho'].strip()
                    if not num_ev or num_ev.upper() in existentes_upper:
                        continue
                    v_ev_dec = (
                        Decimal(str(ev['valor'])).quantize(Decimal('0.01'))
                        if ev.get('valor')
                        else (valor / Decimal(max(qtd_ev, 1))).quantize(Decimal('0.01'))
                    )
                    if status == StatusFaturaContrato.PAGA:
                        st_ev = (
                            StatusEmpenhoContrato.PARCIAL
                            if (val_contrato_ref > 0 and v_ev_dec < val_contrato_ref * Decimal('0.99'))
                            else StatusEmpenhoContrato.PAGO
                        )
                    else:
                        st_ev = StatusEmpenhoContrato.PENDENTE
                    EmpenhoContrato.objects.create(
                        contrato=contrato,
                        numero_empenho=num_ev,
                        numero_processo=numero_processo,
                        tipo=TipoEmpenhoContrato.MENSAL,
                        competencia_inicio=comp_ym,
                        competencia_fim=comp_ym,
                        valor_empenhado=v_ev_dec,
                        valor_liquidado=v_ev_dec if st_ev in (StatusEmpenhoContrato.PAGO, StatusEmpenhoContrato.PARCIAL) else Decimal('0.00'),
                        status=st_ev,
                        data_empenho=data_emissao or timezone.localdate(),
                        data_pagamento=data_pagamento if st_ev in (StatusEmpenhoContrato.PAGO, StatusEmpenhoContrato.PARCIAL) else None,
                        observacao=f'Criado automaticamente a partir da Fatura {numero_fatura}',
                    )
                    existentes_upper.add(num_ev.upper())

        messages.success(request, msg)
        return JsonResponse({'success': True, 'message': msg, 'fatura_id': fatura.id})
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Erro ao salvar fatura: {str(e)}'}, status=500)


@login_required
@gestao_contratual_required
@require_POST
def finalizar_competencia_contrato_api(request, contrato_id):
    """
    Finaliza (declara como paga/encerrada manualmente) ou reabre uma competência mensal do contrato.
    Útil para pagamentos com glosa/desconto em que o valor pago é inferior ao valor mensal integral,
    evitando que o mês permaneça em amarelo (parcial) ou gere alerta em aberto.
    """
    try:
        contrato = get_object_or_404(Contrato, id=contrato_id)
        if request.content_type and 'application/json' in request.content_type:
            data = json.loads(request.body or '{}')
        else:
            data = request.POST

        competencia = (data.get('competencia') or '').strip()
        if not competencia:
            return JsonResponse({'success': False, 'error': 'Competência não informada.'}, status=400)

        finalizar = str(data.get('finalizar', 'true')).strip().lower() in ('1', 'true', 'on', 'sim')
        marcar_faturas_pagas = str(data.get('marcar_faturas_pagas', 'true')).strip().lower() in ('1', 'true', 'on', 'sim')

        comp_key = parse_competencia_ym(competencia) or competencia.strip().lower()
        comp_display = format_competencia_br(comp_key)[0] if (comp_key and '-' in comp_key and len(comp_key) == 7) else competencia

        with transaction.atomic():
            atuais = _normalizar_competencias_encerradas(contrato)
            faturas_marcadas = 0
            if finalizar:
                if marcar_faturas_pagas:
                    fats_comp = [
                        f for f in contrato.faturas.filter(
                            status__in=[StatusFaturaContrato.PENDENTE, StatusFaturaContrato.ATESTADA]
                        )
                        if (parse_competencia_ym(f.competencia) or (f.competencia or '').strip().lower()) == comp_key
                    ]
                    for f in fats_comp:
                        erro_lim = validar_limites_fatura(
                            contrato=contrato,
                            valor_fatura=f.valor,
                            status_fatura=StatusFaturaContrato.PAGA,
                            empenhos_vinculados_limpos=normalizar_empenhos_fatura(f),
                            fatura_excluir_id=f.id,
                            competencia=f.competencia,
                        )
                        if erro_lim:
                            return JsonResponse({'success': False, 'error': erro_lim}, status=400)
                        f.status = StatusFaturaContrato.PAGA
                        if not f.data_pagamento:
                            f.data_pagamento = timezone.localdate()
                        f.save(update_fields=['status', 'data_pagamento', 'atualizado_em'])
                        faturas_marcadas += 1

                atuais.add(comp_key)
                contrato.competencias_encerradas = sorted(atuais)
                contrato.save(update_fields=['competencias_encerradas', 'atualizado_em'])
                extra = f' ({faturas_marcadas} fatura(s) marcada(s) como paga)' if faturas_marcadas > 0 else ''
                msg = f'Competência {comp_display} finalizada e declarada como paga{extra}!'
            else:
                atuais.discard(comp_key)
                contrato.competencias_encerradas = sorted(atuais)
                contrato.save(update_fields=['competencias_encerradas', 'atualizado_em'])
                msg = f'Competência {comp_display} reaberta com sucesso.'

        messages.success(request, msg)
        return JsonResponse({
            'success': True,
            'message': msg,
            'finalizada': finalizar,
            'competencia': comp_display,
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Erro ao atualizar competência: {str(e)}'}, status=500)


@login_required
@gestao_contratual_required
@require_POST
def atualizar_status_fatura_api(request, fatura_id):
    """Atualiza rapidamente a situação de uma fatura diretamente na tabela."""
    try:
        fatura = get_object_or_404(FaturaContrato, id=fatura_id)
        if request.content_type and 'application/json' in request.content_type:
            data = json.loads(request.body or '{}')
        else:
            data = request.POST

        novo_status = (data.get('status') or '').strip()
        if novo_status not in [c[0] for c in StatusFaturaContrato.choices]:
            return JsonResponse({'success': False, 'error': 'Situação inválida.'}, status=400)

        if novo_status != StatusFaturaContrato.GLOSADA:
            erro_limite = validar_limites_fatura(
                contrato=fatura.contrato,
                valor_fatura=fatura.valor,
                status_fatura=novo_status,
                empenhos_vinculados_limpos=normalizar_empenhos_fatura(fatura),
                fatura_excluir_id=fatura.id,
                competencia=fatura.competencia,
            )
            if erro_limite:
                return JsonResponse({'success': False, 'error': erro_limite}, status=400)

        fatura.status = novo_status
        if novo_status == StatusFaturaContrato.PAGA:
            if not fatura.data_pagamento:
                fatura.data_pagamento = timezone.localdate()
        else:
            fatura.data_pagamento = None
        fatura.save()

        return JsonResponse({
            'success': True,
            'message': f'Fatura "{fatura.numero_fatura}" marcada como "{fatura.get_status_display()}".',
            'status': fatura.status,
            'status_display': fatura.get_status_display(),
            'data_pagamento': fatura.data_pagamento.strftime('%d/%m/%Y') if fatura.data_pagamento else '',
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Erro ao atualizar fatura: {str(e)}'}, status=500)


@login_required
@gestao_contratual_required
@require_POST
def excluir_fatura_contrato_api(request, fatura_id):
    """Exclui uma fatura de contrato."""
    try:
        fatura = get_object_or_404(FaturaContrato, id=fatura_id)
        num = fatura.numero_fatura
        fatura.delete()
        msg = f'Fatura "{num}" excluída com sucesso.'
        messages.success(request, msg)
        return JsonResponse({'success': True, 'message': msg})
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Erro ao excluir fatura: {str(e)}'}, status=500)


@login_required
@gestao_contratual_required
@require_POST
def salvar_empenho_contrato_api(request, contrato_id):
    """
    Cria (individualmente ou em lote simultâneo) ou edita Empenho(s) vinculados a um Contrato.
    Suporta payload JSON com chave `empenhos: [...]` para adição múltipla simultânea.
    """
    try:
        contrato = get_object_or_404(Contrato, id=contrato_id)
        if request.content_type and 'application/json' in request.content_type:
            data = json.loads(request.body or '{}')
        else:
            data = request.POST

        # Modo 1: Adição múltipla simultânea (array `empenhos`)
        empenhos_lote = data.get('empenhos')
        if isinstance(empenhos_lote, str):
            try:
                empenhos_lote = json.loads(empenhos_lote)
            except ValueError:
                empenhos_lote = None

        if isinstance(empenhos_lote, list):
            criados = []
            erros = []
            fin_ref_c = calcular_resumo_financeiro_contrato(contrato)
            val_tot_c = fin_ref_c['valor_total_contrato']
            with transaction.atomic():
                for idx, item in enumerate(empenhos_lote, start=1):
                    num_e = (item.get('numero_empenho') or '').strip()
                    num_proc_e = (item.get('numero_processo') or contrato.numero_processo_sei or '').strip()
                    val_emp = parse_decimal_brl(item.get('valor_empenhado'))
                    if not num_e:
                        erros.append(f'Linha {idx}: informe o Nº do Empenho.')
                        continue
                    if val_emp <= 0:
                        erros.append(f'Linha {idx} ({num_e}): informe um valor maior que zero.')
                        continue

                    tipo_e = (item.get('tipo') or TipoEmpenhoContrato.MENSAL).strip()
                    if tipo_e not in [c[0] for c in TipoEmpenhoContrato.choices]:
                        tipo_e = TipoEmpenhoContrato.MENSAL
                    comp_ini = parse_competencia_ym(item.get('competencia_inicio'))
                    comp_fim = parse_competencia_ym(item.get('competencia_fim')) or comp_ini
                    status_e = (item.get('status') or StatusEmpenhoContrato.PENDENTE).strip()
                    if status_e not in [c[0] for c in StatusEmpenhoContrato.choices]:
                        status_e = StatusEmpenhoContrato.PENDENTE

                    # Se o empenho for marcado como pago mas seu valor for menor que o total do contrato,
                    # ele representa automaticamente um pagamento parcial em relação ao todo (liquidando 100% do valor do empenho).
                    if status_e == StatusEmpenhoContrato.PAGO and val_tot_c > 0 and val_emp < (val_tot_c * Decimal('0.99')):
                        status_e = StatusEmpenhoContrato.PARCIAL

                    if status_e in (StatusEmpenhoContrato.PAGO, StatusEmpenhoContrato.PARCIAL):
                        val_liq = val_emp
                    else:
                        val_liq = Decimal('0.00')
                    dt_emp = parse_optional_date(item.get('data_empenho')) or timezone.localdate()
                    dt_pag = parse_optional_date(item.get('data_pagamento'))
                    if status_e in (StatusEmpenhoContrato.PAGO, StatusEmpenhoContrato.PARCIAL) and not dt_pag:
                        dt_pag = timezone.localdate()
                    obs_e = (item.get('observacao') or '').strip()

                    emp = EmpenhoContrato.objects.create(
                        contrato=contrato,
                        numero_empenho=num_e,
                        numero_processo=num_proc_e,
                        tipo=tipo_e,
                        competencia_inicio=comp_ini,
                        competencia_fim=comp_fim,
                        valor_empenhado=val_emp,
                        valor_liquidado=val_liq,
                        status=status_e,
                        data_empenho=dt_emp,
                        data_pagamento=dt_pag,
                        observacao=obs_e,
                    )
                    criados.append(emp)

                if erros and not criados:
                    return JsonResponse({'success': False, 'error': ' '.join(erros)}, status=400)
                if not criados:
                    return JsonResponse({'success': False, 'error': 'Adicione pelo menos um empenho válido.'}, status=400)

                if not contrato.numero_empenho and criados:
                    contrato.numero_empenho = criados[0].numero_empenho
                    contrato.save(update_fields=['numero_empenho'])

            msg = (
                f'{len(criados)} empenho(s) adicionado(s) simultaneamente ao contrato {contrato.numero_contrato}!'
                if len(criados) > 1
                else f'Empenho "{criados[0].numero_empenho}" adicionado ao contrato {contrato.numero_contrato}!'
            )
            messages.success(request, msg)
            return JsonResponse({
                'success': True,
                'message': msg,
                'count': len(criados),
                'empenho_ids': [e.id for e in criados],
                'empenho_id': criados[0].id,
            })

        # Modo 2: Criação ou edição individual
        empenho_id = data.get('empenho_id')
        numero_empenho = (data.get('numero_empenho') or '').strip()
        numero_processo = (data.get('numero_processo') or contrato.numero_processo_sei or '').strip()
        tipo = (data.get('tipo') or TipoEmpenhoContrato.MENSAL).strip()
        if tipo not in [c[0] for c in TipoEmpenhoContrato.choices]:
            tipo = TipoEmpenhoContrato.MENSAL

        comp_inicio = parse_competencia_ym(data.get('competencia_inicio'))
        comp_fim = parse_competencia_ym(data.get('competencia_fim')) or comp_inicio
        valor_empenhado = parse_decimal_brl(data.get('valor_empenhado'))
        status = (data.get('status') or StatusEmpenhoContrato.PENDENTE).strip()
        if status not in [c[0] for c in StatusEmpenhoContrato.choices]:
            status = StatusEmpenhoContrato.PENDENTE

        fin_ref_c = calcular_resumo_financeiro_contrato(contrato)
        val_tot_c = fin_ref_c['valor_total_contrato']
        if status == StatusEmpenhoContrato.PAGO and val_tot_c > 0 and valor_empenhado < (val_tot_c * Decimal('0.99')):
            status = StatusEmpenhoContrato.PARCIAL

        if status in (StatusEmpenhoContrato.PAGO, StatusEmpenhoContrato.PARCIAL):
            valor_liquidado = valor_empenhado
        else:
            valor_liquidado = Decimal('0.00')

        data_empenho = parse_optional_date(data.get('data_empenho'))
        data_pagamento = parse_optional_date(data.get('data_pagamento'))
        if status in (StatusEmpenhoContrato.PAGO, StatusEmpenhoContrato.PARCIAL) and not data_pagamento:
            data_pagamento = timezone.localdate()
        observacao = (data.get('observacao') or '').strip()

        if not numero_empenho:
            return JsonResponse({'success': False, 'error': 'Informe o Número do Empenho.'}, status=400)
        if valor_empenhado <= 0:
            return JsonResponse({'success': False, 'error': 'Informe um Valor de Empenho maior que zero.'}, status=400)

        if empenho_id and str(empenho_id).isdigit():
            emp = get_object_or_404(EmpenhoContrato, id=int(empenho_id), contrato=contrato)
            emp_atual_din = next((e for e in fin_ref_c.get('empenhos', []) if e['id'] == emp.id), None)
            if emp_atual_din:
                ja_utilizado_emp = Decimal(str(emp_atual_din.get('valor_liquidado') or 0)).quantize(Decimal('0.01'))
                if valor_empenhado + Decimal('0.01') < ja_utilizado_emp:
                    return JsonResponse({
                        'success': False,
                        'error': (
                            f'O valor do empenho ({format_brl(valor_empenhado)}) não pode ser menor '
                            f'do que o valor já utilizado pelas faturas pagas vinculadas ({format_brl(ja_utilizado_emp)}).'
                        ),
                    }, status=400)
            emp.numero_empenho = numero_empenho
            emp.numero_processo = numero_processo
            emp.tipo = tipo
            emp.competencia_inicio = comp_inicio
            emp.competencia_fim = comp_fim
            emp.valor_empenhado = valor_empenhado
            emp.valor_liquidado = valor_liquidado
            emp.status = status
            emp.data_empenho = data_empenho
            emp.data_pagamento = data_pagamento
            emp.observacao = observacao
            emp.save()
            msg = f'Empenho "{emp.numero_empenho}" atualizado com sucesso!'
        else:
            emp = EmpenhoContrato.objects.create(
                contrato=contrato,
                numero_empenho=numero_empenho,
                numero_processo=numero_processo,
                tipo=tipo,
                competencia_inicio=comp_inicio,
                competencia_fim=comp_fim,
                valor_empenhado=valor_empenhado,
                valor_liquidado=valor_liquidado,
                status=status,
                data_empenho=data_empenho or timezone.localdate(),
                data_pagamento=data_pagamento,
                observacao=observacao,
            )
            if not contrato.numero_empenho:
                contrato.numero_empenho = numero_empenho
                contrato.save(update_fields=['numero_empenho'])
            msg = f'Empenho "{emp.numero_empenho}" adicionado ao contrato {contrato.numero_contrato}!'

        messages.success(request, msg)
        return JsonResponse({'success': True, 'message': msg, 'empenho_id': emp.id})
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Erro ao salvar empenho: {str(e)}'}, status=500)


@login_required
@gestao_contratual_required
@require_POST
def atualizar_status_empenho_api(request, empenho_id):
    """Atualiza rapidamente o status de pagamento de um empenho."""
    try:
        emp = get_object_or_404(EmpenhoContrato, id=empenho_id)
        if request.content_type and 'application/json' in request.content_type:
            data = json.loads(request.body or '{}')
        else:
            data = request.POST

        novo_status = (data.get('status') or '').strip()
        if novo_status not in [c[0] for c in StatusEmpenhoContrato.choices]:
            return JsonResponse({'success': False, 'error': 'Situação de empenho inválida.'}, status=400)

        fin_ref_c = calcular_resumo_financeiro_contrato(emp.contrato)
        val_tot_c = fin_ref_c['valor_total_contrato']
        v_emp = Decimal(emp.valor_empenhado or 0)
        if novo_status == StatusEmpenhoContrato.PAGO and val_tot_c > 0 and v_emp < (val_tot_c * Decimal('0.99')):
            novo_status = StatusEmpenhoContrato.PARCIAL

        emp.status = novo_status
        if novo_status in (StatusEmpenhoContrato.PAGO, StatusEmpenhoContrato.PARCIAL):
            emp.valor_liquidado = v_emp
            if not emp.data_pagamento:
                emp.data_pagamento = timezone.localdate()
        else:
            emp.valor_liquidado = Decimal('0.00')
            emp.data_pagamento = None
        emp.save()

        return JsonResponse({
            'success': True,
            'message': f'Empenho "{emp.numero_empenho}" atualizado para "{emp.get_status_display()}".',
            'status': emp.status,
            'status_display': emp.get_status_display(),
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Erro ao atualizar empenho: {str(e)}'}, status=500)


@login_required
@gestao_contratual_required
@require_POST
def excluir_empenho_contrato_api(request, empenho_id):
    """Remove um empenho vinculado a um contrato."""
    try:
        emp = get_object_or_404(EmpenhoContrato, id=empenho_id)
        num = emp.numero_empenho
        emp.delete()
        msg = f'Empenho "{num}" excluído com sucesso.'
        messages.success(request, msg)
        return JsonResponse({'success': True, 'message': msg})
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Erro ao excluir empenho: {str(e)}'}, status=500)

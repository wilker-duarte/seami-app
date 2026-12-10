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


def iter_ym_range(start_ym, end_ym, max_months=60):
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


def calcular_resumo_financeiro_contrato(contrato, today=None):
    """
    Calcula a visão completa de empenhos, cronograma mensal até o final do contrato,
    identificação de meses pagos (antes ou depois do mês atual), alertas de empenhos
    do mês não pago e totais ('quanto já foi' vs 'quanto falta para finalizar').
    """
    if today is None:
        today = timezone.localdate()
    atual_ym = f"{today.year:04d}-{today.month:02d}"

    empenhos_objs = list(contrato.empenhos.all().order_by('competencia_inicio', 'id'))
    faturas_objs = list(contrato.faturas.all().order_by('-data_emissao', '-id'))

    # 1. Determina todos os meses da vigência até o final do contrato
    if contrato.data_inicio and contrato.data_fim:
        start_ym = f"{contrato.data_inicio.year:04d}-{contrato.data_inicio.month:02d}"
        end_ym = f"{contrato.data_fim.year:04d}-{contrato.data_fim.month:02d}"
        meses_set = set(iter_ym_range(start_ym, end_ym, max_months=60))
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
            for ym in iter_ym_range(ci, cf, max_months=24):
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

    for emp in empenhos_objs:
        v_emp = Decimal(emp.valor_empenhado or 0)
        v_liq = Decimal(emp.valor_liquidado or 0)
        if emp.status == StatusEmpenhoContrato.PAGO and v_liq <= 0:
            v_liq = v_emp
        v_rest = max(Decimal('0.00'), v_emp - v_liq)

        total_empenhado += v_emp
        total_liquidado_empenhos += v_liq

        ci = parse_competencia_ym(emp.competencia_inicio)
        cf = parse_competencia_ym(emp.competencia_fim) or ci
        if emp.tipo == TipoEmpenhoContrato.ANUAL:
            if ci and cf and cf != ci:
                meses_cobertos = [m for m in iter_ym_range(ci, cf, max_months=24) if m in empenhos_por_mes]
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

        # Determina alerta individual do empenho (não pago e competência <= mês atual)
        emp_alerta = (
            contrato.status != StatusContrato.ENCERRADO
            and emp.status != StatusEmpenhoContrato.PAGO
            and bool(ci and ci <= atual_ym)
        )
        emp_posicao = 'atual' if ci == atual_ym else ('anterior' if (ci and ci < atual_ym) else ('futuro' if ci else 'geral'))

        empenhos_list.append({
            'id': emp.id,
            'contrato_id': contrato.id,
            'numero_empenho': emp.numero_empenho,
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
            'status': emp.status,
            'status_display': emp.get_status_display(),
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

        for emp_obj, n_meses in emps_m:
            empenhos_nums.append(emp_obj.numero_empenho)
            v_e = Decimal(emp_obj.valor_empenhado or 0)
            v_l = Decimal(emp_obj.valor_liquidado or 0)
            if emp_obj.status == StatusEmpenhoContrato.PAGO and v_l <= 0:
                v_l = v_e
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
        tem_fatura_paga = any(f.status == StatusFaturaContrato.PAGA for f in fats_m)
        tem_empenho_mensal_pago = any(
            e.tipo == TipoEmpenhoContrato.MENSAL and e.status == StatusEmpenhoContrato.PAGO
            for e, _ in emps_m
        )

        # Evita dupla contagem entre fatura paga e empenho mensal pago do mesmo mês
        valor_pago_m = max(val_liq_mensal + val_liq_anual_rateio, val_faturas_pagas_m)
        valor_empenhado_m = val_emp_mensal + val_emp_anual_rateio
        valor_falta_m = max(Decimal('0.00'), valor_mensal_ref - valor_pago_m) if valor_mensal_ref > 0 else Decimal('0.00')

        esta_pago = False
        if valor_mensal_ref > 0:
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
            status_mes_label = 'Pago (Antecipado)' if posicao == 'futuro' else 'Pago'
        elif valor_pago_m > 0:
            status_mes = 'parcial'
            status_mes_label = 'Pago Parcial'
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
            'empenhos_nums': list(dict.fromkeys(empenhos_nums)),
            'qtd_empenhos': len(emps_m),
            'qtd_faturas': len(fats_m),
            'valor_previsto': float(valor_mensal_ref),
            'valor_previsto_fmt': format_brl(valor_mensal_ref),
            'valor_empenhado': float(valor_empenhado_m),
            'valor_empenhado_fmt': format_brl(valor_empenhado_m),
            'valor_pago': float(valor_pago_m),
            'valor_pago_fmt': format_brl(valor_pago_m),
            'valor_falta': float(valor_falta_m),
            'valor_falta_fmt': format_brl(valor_falta_m),
            'valor_falta_raw': format_brl_num(valor_falta_m if valor_falta_m > 0 else valor_mensal_ref),
        })

    # 4. Consolida "Quanto já foi" e "Quanto falta para finalizar"
    soma_faturas_pagas_total = sum(
        (Decimal(f.valor or 0) for f in faturas_objs if f.status == StatusFaturaContrato.PAGA),
        Decimal('0.00')
    )
    valor_ja_pago = max(soma_pago_cronograma, total_liquidado_empenhos, soma_faturas_pagas_total)
    valor_falta_finalizar = max(Decimal('0.00'), valor_total_contrato - valor_ja_pago)
    pct_executado = (
        min(100.0, round(float((valor_ja_pago / valor_total_contrato) * Decimal('100')), 1))
        if valor_total_contrato > 0
        else 0.0
    )
    valor_empenhado_pendente = max(Decimal('0.00'), total_empenhado - valor_ja_pago)
    pct_empenhado_pendente = (
        min(max(0.0, round(100.0 - pct_executado, 1)), round(float((valor_empenhado_pendente / valor_total_contrato) * Decimal('100')), 1))
        if valor_total_contrato > 0
        else 0.0
    )
    pct_falta = max(0.0, round(100.0 - pct_executado, 1))
    meses_ate_hoje = sum(1 for m in cronograma_meses if m['posicao'] in ('anterior', 'atual'))
    pct_tempo_decorrido = (
        min(100.0, round((meses_ate_hoje / total_meses) * 100.0, 1))
        if total_meses > 0
        else 0.0
    )
    pct_meses_pagos = (
        min(100.0, round((meses_pagos_count / total_meses) * 100.0, 1))
        if total_meses > 0
        else 0.0
    )
    if len(meses_alerta) > 0:
        ritmo_status = 'atrasado'
        ritmo_label = 'Atenção: pendência no mês'
    elif pct_executado > pct_tempo_decorrido + 2:
        ritmo_status = 'adiantado'
        ritmo_label = 'Adiantado no cronograma'
    else:
        ritmo_status = 'em_dia'
        ritmo_label = 'Em dia com a vigência'

    meses_restantes_count = max(0, total_meses - meses_pagos_count)

    return {
        'empenhos': empenhos_list,
        'total_empenhos': len(empenhos_list),
        'cronograma_meses': cronograma_meses,
        'total_meses': total_meses,
        'meses_pagos_count': meses_pagos_count,
        'meses_pagos_antes_count': meses_pagos_antes_count,
        'meses_pagos_depois_count': meses_pagos_depois_count,
        'meses_restantes_count': meses_restantes_count,
        'mes_atual_ym': atual_ym,
        'mes_atual_pago': mes_atual_pago,
        'meses_alerta': meses_alerta,
        'total_alertas': len(meses_alerta),
        'tem_alerta': len(meses_alerta) > 0,
        'tem_alerta_mes_atual': tem_alerta_mes_atual,
        'valor_total_contrato': valor_total_contrato,
        'valor_total_contrato_fmt': format_brl(valor_total_contrato),
        'total_empenhado': total_empenhado,
        'total_empenhado_fmt': format_brl(total_empenhado),
        'valor_empenhado_pendente': valor_empenhado_pendente,
        'valor_empenhado_pendente_fmt': format_brl(valor_empenhado_pendente),
        'valor_ja_pago': valor_ja_pago,
        'valor_ja_pago_fmt': format_brl(valor_ja_pago),
        'valor_falta_finalizar': valor_falta_finalizar,
        'valor_falta_finalizar_fmt': format_brl(valor_falta_finalizar),
        'pct_executado': pct_executado,
        'pct_empenhado_pendente': pct_empenhado_pendente,
        'pct_falta': pct_falta,
        'pct_tempo_decorrido': pct_tempo_decorrido,
        'pct_meses_pagos': pct_meses_pagos,
        'ritmo_status': ritmo_status,
        'ritmo_label': ritmo_label,
    }


def build_contratos_dashboard_summary(today=None):
    """Resumo consolidado de contratos e empenhos para exibição no Painel Geral."""
    if today is None:
        today = timezone.localdate()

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
        fin = calcular_resumo_financeiro_contrato(c, today=today)
        soma_mensal_vigente += Decimal(c.valor_mensal or 0)
        soma_anual_vigente += Decimal(c.valor_anual or 0)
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
        'total_contratos': len(contratos),
        'total_vigentes': len(vigentes),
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


def montar_dados_contrato(c, today=None):
    """Monta dicionário completo de um contrato (resumo financeiro, empenhos, meses, faturas agrupadas e anexos)."""
    if today is None:
        today = timezone.localdate()

    faturas_objs = list(c.faturas.all().order_by('-data_emissao', '-id'))
    fin_c = calcular_resumo_financeiro_contrato(c, today=today)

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
        fat_dict = {
            'id': fat.id,
            'contrato_id': c.id,
            'competencia': fat.competencia,
            'numero_fatura': fat.numero_fatura,
            'numero_processo': fat.numero_processo or '',
            'numero_empenho': fat.numero_empenho or '',
            'valor': float(val_fat),
            'valor_fmt': format_brl(val_fat),
            'valor_raw': format_brl_num(val_fat),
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
        grp['soma_lancado'] += val_fat
        if fat.status == StatusFaturaContrato.PAGA:
            grp['soma_pago'] += val_fat
            grp['qtd_pagas'] += 1

    faturas_por_mes = []
    for grp in sorted(faturas_grupos_map.values(), key=lambda g: g['sort_key'], reverse=True):
        s_lanc = grp['soma_lancado']
        s_pago = grp['soma_pago']
        falta_pago = max(Decimal('0.00'), valor_meta_mensal_c - s_pago) if valor_meta_mensal_c > 0 else Decimal('0.00')
        falta_lancar = max(Decimal('0.00'), valor_meta_mensal_c - s_lanc) if valor_meta_mensal_c > 0 else Decimal('0.00')
        pct_pago = (
            min(100.0, round(float((s_pago / valor_meta_mensal_c) * Decimal('100')), 1))
            if valor_meta_mensal_c > 0 else (100.0 if s_pago > 0 else 0.0)
        )
        pct_lanc = (
            min(100.0, round(float((s_lanc / valor_meta_mensal_c) * Decimal('100')), 1))
            if valor_meta_mensal_c > 0 else (100.0 if s_lanc > 0 else 0.0)
        )
        mes_completo_pago = (s_pago >= valor_meta_mensal_c * Decimal('0.99')) if valor_meta_mensal_c > 0 else (grp['qtd_pagas'] == len(grp['faturas']))
        mes_completo_lancado = (s_lanc >= valor_meta_mensal_c * Decimal('0.99')) if valor_meta_mensal_c > 0 else True
        faturas_por_mes.append({
            'ym': grp['ym'],
            'competencia_display': grp['competencia_display'],
            'competencia_input': grp['competencia_input'],
            'faturas': grp['faturas'],
            'qtd_notas': len(grp['faturas']),
            'qtd_pagas': grp['qtd_pagas'],
            'soma_lancado_fmt': format_brl(s_lanc),
            'soma_pago_fmt': format_brl(s_pago),
            'valor_meta_mes_fmt': format_brl(valor_meta_mensal_c),
            'falta_pago': float(falta_pago),
            'falta_pago_fmt': format_brl(falta_pago),
            'falta_lancar': float(falta_lancar),
            'falta_lancar_fmt': format_brl(falta_lancar),
            'falta_lancar_raw': format_brl_num(falta_lancar if falta_lancar > 0 else valor_meta_mensal_c),
            'pct_pago_mes': pct_pago,
            'pct_lancado_mes': pct_lanc,
            'mes_completo_pago': mes_completo_pago,
            'mes_completo_lancado': mes_completo_lancado,
        })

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

    return {
        'id': c.id,
        'numero_contrato': c.numero_contrato,
        'numero_processo_sei': c.numero_processo_sei or '',
        'objeto': c.objeto,
        'empresa_contratada': c.empresa_contratada or '',
        'valor_mensal': float(c.valor_mensal or 0),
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
        'faturas_json': json.dumps(faturas_list),
        'total_faturas': len(faturas_list),
        'total_meses_faturados': len(faturas_por_mes),
        'faturas_pagas': faturas_pagas_c,
        'soma_faturas_fmt': format_brl(soma_faturas_c),
        # Empenhos & Cronograma Financeiro até o fim do contrato
        'empenhos': fin_c['empenhos'],
        'empenhos_json': json.dumps(fin_c['empenhos']),
        'total_empenhos': fin_c['total_empenhos'],
        'cronograma_meses': fin_c['cronograma_meses'],
        'total_meses': fin_c['total_meses'],
        'meses_pagos_count': fin_c['meses_pagos_count'],
        'meses_pagos_antes_count': fin_c['meses_pagos_antes_count'],
        'meses_pagos_depois_count': fin_c['meses_pagos_depois_count'],
        'meses_restantes_count': fin_c['meses_restantes_count'],
        'mes_atual_ym': fin_c['mes_atual_ym'],
        'mes_atual_pago': fin_c['mes_atual_pago'],
        'meses_alerta': fin_c['meses_alerta'],
        'total_alertas': fin_c['total_alertas'],
        'tem_alerta': fin_c['tem_alerta'],
        'tem_alerta_mes_atual': fin_c['tem_alerta_mes_atual'],
        'valor_total_contrato_fmt': fin_c['valor_total_contrato_fmt'],
        'total_empenhado_fmt': fin_c['total_empenhado_fmt'],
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
    """Página dedicada com todos os detalhes, barra dinâmica, meses, empenhos e faturas de um contrato."""
    today = timezone.localdate()
    contrato_obj = get_object_or_404(
        Contrato.objects.prefetch_related('faturas', 'anexos', 'empenhos'),
        id=contrato_id
    )
    contrato_data = montar_dados_contrato(contrato_obj, today=today)
    context = {
        'active_tab': 'gestao_contratual',
        'active_module': 'contratos',
        'c': contrato_data,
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
    contratos_vigentes = [c for c in all_contratos if c.status in (StatusContrato.VIGENTE, StatusContrato.EM_RENOVACAO)]
    soma_mensal_vigente = sum((c.valor_mensal or Decimal('0.00')) for c in contratos_vigentes)
    soma_anual_vigente = sum((c.valor_anual or Decimal('0.00')) for c in contratos_vigentes)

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
        fin_all = calcular_resumo_financeiro_contrato(c_all, today=today)
        if c_all.status in (StatusContrato.VIGENTE, StatusContrato.EM_RENOVACAO):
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
            total_faturas_geral += 1
            if f_all.status == StatusFaturaContrato.PAGA:
                total_faturas_pagas += 1
                soma_faturas_pagas += (f_all.valor or Decimal('0.00'))
            else:
                total_faturas_pendentes += 1
                soma_faturas_pendentes += (f_all.valor or Decimal('0.00'))

    contratos_cards = [montar_dados_contrato(c, today=today) for c in contratos_qs]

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
            'total_vigentes': len(contratos_vigentes),
            'soma_mensal_fmt': format_brl(soma_mensal_vigente),
            'soma_anual_fmt': format_brl(soma_anual_vigente),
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
                    status_e = (emp_item.get('status') or StatusEmpenhoContrato.PENDENTE).strip()
                    if status_e not in [c[0] for c in StatusEmpenhoContrato.choices]:
                        status_e = StatusEmpenhoContrato.PENDENTE
                    val_liq = parse_decimal_brl(emp_item.get('valor_liquidado'))
                    if status_e == StatusEmpenhoContrato.PAGO and val_liq <= 0:
                        val_liq = val_emp
                    elif status_e == StatusEmpenhoContrato.PENDENTE:
                        val_liq = Decimal('0.00')
                    dt_pag = parse_optional_date(emp_item.get('data_pagamento'))
                    if status_e == StatusEmpenhoContrato.PAGO and not dt_pag:
                        dt_pag = timezone.localdate()
                    obs_e = (emp_item.get('observacao') or '').strip()

                    if emp_id and str(emp_id).isdigit():
                        emp_obj = EmpenhoContrato.objects.filter(id=int(emp_id), contrato=contrato).first()
                        if emp_obj:
                            emp_obj.numero_empenho = num_e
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
        numero_processo = (data.get('numero_processo') or '').strip()
        numero_empenho = (data.get('numero_empenho') or '').strip()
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

        if fatura_id and str(fatura_id).isdigit():
            fatura = get_object_or_404(FaturaContrato, id=int(fatura_id), contrato=contrato)
            fatura.competencia = competencia
            fatura.numero_fatura = numero_fatura
            fatura.numero_processo = numero_processo
            fatura.numero_empenho = numero_empenho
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
                numero_empenho=numero_empenho or contrato.numero_empenho,
                valor=valor,
                data_emissao=data_emissao,
                data_vencimento=data_vencimento,
                data_pagamento=data_pagamento,
                status=status,
                observacao=observacao,
                documento=documento,
            )
            msg = f'Fatura "{fatura.numero_fatura}" ({fatura.competencia}) registrada no contrato {contrato.numero_contrato}!'

        messages.success(request, msg)
        return JsonResponse({'success': True, 'message': msg, 'fatura_id': fatura.id})
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Erro ao salvar fatura: {str(e)}'}, status=500)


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
            with transaction.atomic():
                for idx, item in enumerate(empenhos_lote, start=1):
                    num_e = (item.get('numero_empenho') or '').strip()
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
                    val_liq = parse_decimal_brl(item.get('valor_liquidado'))
                    if status_e == StatusEmpenhoContrato.PAGO and val_liq <= 0:
                        val_liq = val_emp
                    elif status_e == StatusEmpenhoContrato.PENDENTE:
                        val_liq = Decimal('0.00')
                    dt_emp = parse_optional_date(item.get('data_empenho')) or timezone.localdate()
                    dt_pag = parse_optional_date(item.get('data_pagamento'))
                    if status_e == StatusEmpenhoContrato.PAGO and not dt_pag:
                        dt_pag = timezone.localdate()
                    obs_e = (item.get('observacao') or '').strip()

                    emp = EmpenhoContrato.objects.create(
                        contrato=contrato,
                        numero_empenho=num_e,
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
        tipo = (data.get('tipo') or TipoEmpenhoContrato.MENSAL).strip()
        if tipo not in [c[0] for c in TipoEmpenhoContrato.choices]:
            tipo = TipoEmpenhoContrato.MENSAL

        comp_inicio = parse_competencia_ym(data.get('competencia_inicio'))
        comp_fim = parse_competencia_ym(data.get('competencia_fim')) or comp_inicio
        valor_empenhado = parse_decimal_brl(data.get('valor_empenhado'))
        status = (data.get('status') or StatusEmpenhoContrato.PENDENTE).strip()
        if status not in [c[0] for c in StatusEmpenhoContrato.choices]:
            status = StatusEmpenhoContrato.PENDENTE

        valor_liquidado = parse_decimal_brl(data.get('valor_liquidado'))
        if status == StatusEmpenhoContrato.PAGO and valor_liquidado <= 0:
            valor_liquidado = valor_empenhado
        elif status == StatusEmpenhoContrato.PENDENTE:
            valor_liquidado = Decimal('0.00')

        data_empenho = parse_optional_date(data.get('data_empenho'))
        data_pagamento = parse_optional_date(data.get('data_pagamento'))
        if status == StatusEmpenhoContrato.PAGO and not data_pagamento:
            data_pagamento = timezone.localdate()
        observacao = (data.get('observacao') or '').strip()

        if not numero_empenho:
            return JsonResponse({'success': False, 'error': 'Informe o Número do Empenho.'}, status=400)
        if valor_empenhado <= 0:
            return JsonResponse({'success': False, 'error': 'Informe um Valor de Empenho maior que zero.'}, status=400)

        if empenho_id and str(empenho_id).isdigit():
            emp = get_object_or_404(EmpenhoContrato, id=int(empenho_id), contrato=contrato)
            emp.numero_empenho = numero_empenho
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

        emp.status = novo_status
        if novo_status == StatusEmpenhoContrato.PAGO:
            emp.valor_liquidado = emp.valor_empenhado
            if not emp.data_pagamento:
                emp.data_pagamento = timezone.localdate()
        elif novo_status == StatusEmpenhoContrato.PENDENTE:
            emp.valor_liquidado = Decimal('0.00')
            emp.data_pagamento = None
        else:
            v_liq_in = data.get('valor_liquidado')
            if v_liq_in not in (None, ''):
                emp.valor_liquidado = parse_decimal_brl(v_liq_in)
            elif not emp.valor_liquidado or emp.valor_liquidado <= 0 or emp.valor_liquidado >= emp.valor_empenhado:
                emp.valor_liquidado = (Decimal(emp.valor_empenhado or 0) / Decimal('2')).quantize(Decimal('0.01'))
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

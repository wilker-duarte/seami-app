import json
from decimal import Decimal, InvalidOperation
from datetime import datetime
from django.shortcuts import render, get_object_or_404
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.views.decorators.http import require_POST
from django.http import JsonResponse
from django.utils import timezone
from django.db.models import Q

from accounts.permissions import diretor_required
from presencas.models import (
    Contrato, StatusContrato,
    FaturaContrato, StatusFaturaContrato,
    AnexoContrato,
    Orgao, StatusRecebimentoAcordo, Aluno,
)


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


@login_required
@diretor_required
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

    contratos_qs = Contrato.objects.all().prefetch_related('faturas', 'anexos').order_by('-criado_em', 'numero_contrato')
    if q_contrato:
        contratos_qs = contratos_qs.filter(
            Q(numero_contrato__icontains=q_contrato) |
            Q(numero_processo_sei__icontains=q_contrato) |
            Q(objeto__icontains=q_contrato) |
            Q(empresa_contratada__icontains=q_contrato) |
            Q(numero_empenho__icontains=q_contrato) |
            Q(observacoes__icontains=q_contrato)
        )
    if status_contrato in [c[0] for c in StatusContrato.choices]:
        contratos_qs = contratos_qs.filter(status=status_contrato)

    all_contratos = list(Contrato.objects.all().prefetch_related('faturas'))
    total_contratos_geral = len(all_contratos)
    contratos_vigentes = [c for c in all_contratos if c.status == StatusContrato.VIGENTE]
    soma_mensal_vigente = sum((c.valor_mensal or Decimal('0.00')) for c in contratos_vigentes)
    soma_anual_vigente = sum((c.valor_anual or Decimal('0.00')) for c in contratos_vigentes)

    total_faturas_geral = 0
    total_faturas_pagas = 0
    total_faturas_pendentes = 0
    soma_faturas_pagas = Decimal('0.00')
    soma_faturas_pendentes = Decimal('0.00')
    for c_all in all_contratos:
        for f_all in c_all.faturas.all():
            total_faturas_geral += 1
            if f_all.status == StatusFaturaContrato.PAGA:
                total_faturas_pagas += 1
                soma_faturas_pagas += (f_all.valor or Decimal('0.00'))
            else:
                total_faturas_pendentes += 1
                soma_faturas_pendentes += (f_all.valor or Decimal('0.00'))

    contratos_cards = []
    for c in contratos_qs:
        faturas_objs = list(c.faturas.all().order_by('-data_emissao', '-id'))
        faturas_list = []
        soma_faturas_c = Decimal('0.00')
        faturas_pagas_c = 0
        for fat in faturas_objs:
            soma_faturas_c += (fat.valor or Decimal('0.00'))
            if fat.status == StatusFaturaContrato.PAGA:
                faturas_pagas_c += 1
            faturas_list.append({
                'id': fat.id,
                'contrato_id': c.id,
                'competencia': fat.competencia,
                'numero_fatura': fat.numero_fatura,
                'numero_empenho': fat.numero_empenho or '',
                'valor': float(fat.valor or 0),
                'valor_fmt': format_brl(fat.valor),
                'valor_raw': format_brl_num(fat.valor),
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

        contratos_cards.append({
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
            'faturas': faturas_list,
            'faturas_json': json.dumps(faturas_list),
            'total_faturas': len(faturas_list),
            'faturas_pagas': faturas_pagas_c,
            'soma_faturas_fmt': format_brl(soma_faturas_c),
        })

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
        'contratos_cards': contratos_cards,
        'contratos_report_json': json.dumps(contratos_report_data),
        'contratos_metrics': {
            'total_contratos': total_contratos_geral,
            'total_vigentes': len(contratos_vigentes),
            'soma_mensal_fmt': format_brl(soma_mensal_vigente),
            'soma_anual_fmt': format_brl(soma_anual_vigente),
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
@diretor_required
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

        messages.success(request, msg)
        return JsonResponse({
            'success': True,
            'message': msg,
            'contrato_id': contrato.id,
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Erro ao salvar contrato: {str(e)}'}, status=500)


@login_required
@diretor_required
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
@diretor_required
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
@diretor_required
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
@diretor_required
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
@diretor_required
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

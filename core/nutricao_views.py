import csv
import json
import calendar
from datetime import datetime, date, timedelta
from django.shortcuts import render
from django.contrib.auth.decorators import login_required
from django.views.decorators.http import require_POST
from django.http import JsonResponse, HttpResponse
from django.utils import timezone

from presencas.models import (
    RegistroNutricao, DiaNaoLetivo, RegistroPresenca, StatusPresenca,
    get_dia_nao_letivo
)

MONTH_NAMES_PT = [
    '', 'Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho',
    'Julho', 'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro'
]

WEEKDAY_NAMES_PT = [
    'Segunda-feira', 'Terça-feira', 'Quarta-feira',
    'Quinta-feira', 'Sexta-feira', 'Sábado', 'Domingo'
]


@login_required
def nutricao_view(request):
    """
    Módulo V: Nutrição (Controle Diário de Refeições).
    4 refeições diárias: Colação, Almoço, Lanche e Jantar.
    Permite às nutricionistas registrar a quantidade de crianças por refeição em cada dia,
    atendendo ao mesmo calendário das chamadas (dias úteis, feriados e recessos) e gerando
    a planilha mensal consolidada para conferência com a Nota Fiscal da empresa fornecedora.
    """
    today = timezone.localdate()
    date_str = request.GET.get('date')
    if date_str:
        try:
            current_date = datetime.strptime(date_str.strip(), '%Y-%m-%d').date()
        except ValueError:
            current_date = today
    else:
        current_date = today

    year = current_date.year
    month = current_date.month
    num_days = calendar.monthrange(year, month)[1]
    first_day_of_month = date(year, month, 1)
    last_day_of_month = date(year, month, num_days)

    prev_month_last_day = first_day_of_month - timedelta(days=1)
    prev_date_str = prev_month_last_day.replace(day=min(current_date.day, prev_month_last_day.day)).isoformat()

    next_month_first_day = last_day_of_month + timedelta(days=1)
    next_num_days = calendar.monthrange(next_month_first_day.year, next_month_first_day.month)[1]
    next_date_str = next_month_first_day.replace(day=min(current_date.day, next_num_days)).isoformat()

    # Feriados / Dias Não Letivos gerais (mesmo calendário das chamadas)
    dias_nao_letivos_qs = DiaNaoLetivo.objects.filter(
        turma__isnull=True,
        data_inicio__lte=last_day_of_month,
        data_fim__gte=first_day_of_month
    )
    feriados_por_data = {}
    for fer in dias_nao_letivos_qs:
        f_start = max(fer.data_inicio, first_day_of_month)
        f_end = min(fer.data_fim, last_day_of_month)
        curr = f_start
        while curr <= f_end:
            feriados_por_data[curr] = fer
            curr += timedelta(days=1)

    feriado_atual = feriados_por_data.get(current_date)
    is_feriado_atual = feriado_atual is not None

    # Registros de nutrição do mês
    registros_mes_qs = RegistroNutricao.objects.filter(
        data__gte=first_day_of_month,
        data__lte=last_day_of_month
    ).select_related('registrado_por', 'modificado_por').order_by('data')
    registros_por_data = {r.data: r for r in registros_mes_qs}

    # Monta a grade do calendário mensal (idêntico à tela de Chamada)
    start_weekday = (first_day_of_month.weekday() + 1) % 7
    calendar_days = [{'is_padding': True} for _ in range(start_weekday)]

    for day_num in range(1, num_days + 1):
        d_obj = date(year, month, day_num)
        feriado_dia = feriados_por_data.get(d_obj)
        is_feriado_dia = feriado_dia is not None
        reg_dia = None if is_feriado_dia else registros_por_data.get(d_obj)
        calendar_days.append({
            'is_padding': False,
            'day': day_num,
            'date': d_obj.isoformat(),
            'is_selected': d_obj == current_date,
            'is_today': d_obj == today,
            'is_weekend': d_obj.weekday() in (5, 6),
            'has_registro': reg_dia is not None,
            'total_dia': reg_dia.total_dia if reg_dia else 0,
            'is_feriado': is_feriado_dia,
            'feriado_info': feriado_dia,
        })

    # Registro do dia selecionado
    registro_atual = None if is_feriado_atual else registros_por_data.get(current_date)

    # Referência informativa de crianças presentes na chamada do dia (opcional)
    criancas_presentes_chamada_dia = 0
    if not is_feriado_atual:
        criancas_presentes_chamada_dia = RegistroPresenca.objects.filter(
            data=current_date,
            status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL]
        ).count()

    # Planilha Mensal de Conferência (Nota Fiscal) — todos os dias úteis do mês
    planilha_mensal = []
    total_colacao = 0
    total_almoco = 0
    total_lanche = 0
    total_jantar = 0
    dias_registrados = 0
    dias_uteis_mes = 0

    for day_num in range(1, num_days + 1):
        d_obj = date(year, month, day_num)
        is_weekend = d_obj.weekday() >= 5
        fer_d = feriados_por_data.get(d_obj)
        reg_d = None if fer_d else registros_por_data.get(d_obj)

        # Exibe todos os dias úteis (Seg-Sex) ou finais de semana que tenham registro salvo
        if is_weekend and not reg_d:
            continue

        if not is_weekend and not fer_d:
            dias_uteis_mes += 1

        col_val = reg_d.colacao if reg_d else 0
        alm_val = reg_d.almoco if reg_d else 0
        lan_val = reg_d.lanche if reg_d else 0
        jan_val = reg_d.jantar if reg_d else 0
        tot_val = col_val + alm_val + lan_val + jan_val

        if reg_d:
            dias_registrados += 1
            total_colacao += col_val
            total_almoco += alm_val
            total_lanche += lan_val
            total_jantar += jan_val

        planilha_mensal.append({
            'data': d_obj,
            'data_iso': d_obj.isoformat(),
            'data_fmt': d_obj.strftime('%d/%m/%Y'),
            'dia_semana': WEEKDAY_NAMES_PT[d_obj.weekday()],
            'is_feriado': fer_d is not None,
            'feriado_desc': f"{fer_d.get_tipo_display()}: {fer_d.descricao}" if fer_d else '',
            'is_selected': d_obj == current_date,
            'is_today': d_obj == today,
            'has_registro': reg_d is not None,
            'colacao': col_val,
            'almoco': alm_val,
            'lanche': lan_val,
            'jantar': jan_val,
            'total_dia': tot_val,
            'observacao': reg_d.observacao if reg_d else '',
            'registrado_por': reg_d.registrado_por_display if reg_d else '',
        })

    total_geral_refeicoes = total_colacao + total_almoco + total_lanche + total_jantar
    div_media = dias_registrados if dias_registrados > 0 else 1

    planilha_export_data = [
        {
            'data_fmt': row['data_fmt'],
            'dia_semana': row['dia_semana'],
            'is_feriado': row['is_feriado'],
            'feriado_desc': row['feriado_desc'],
            'has_registro': row['has_registro'],
            'colacao': row['colacao'],
            'almoco': row['almoco'],
            'lanche': row['lanche'],
            'jantar': row['jantar'],
            'total_dia': row['total_dia'],
            'observacao': row['observacao'],
        }
        for row in planilha_mensal
    ]

    month_label = f"{MONTH_NAMES_PT[month]} / {year}"
    selected_date_full_label = f"{WEEKDAY_NAMES_PT[current_date.weekday()]}, {current_date.strftime('%d/%m/%Y')}"

    context = {
        'active_tab': 'nutricao',
        'active_module': 'nutricao',
        'today': today.isoformat(),
        'selected_date': current_date.isoformat(),
        'selected_date_fmt': current_date.strftime('%d/%m/%Y'),
        'selected_date_full_label': selected_date_full_label,
        'selected_year': year,
        'selected_month': month,
        'month_label': month_label,
        'prev_date_str': prev_date_str,
        'next_date_str': next_date_str,
        'calendar_days': calendar_days,
        'is_feriado_atual': is_feriado_atual,
        'feriado_atual': feriado_atual,
        'is_weekend_atual': current_date.weekday() >= 5,
        'registro_atual': registro_atual,
        'criancas_presentes_chamada_dia': criancas_presentes_chamada_dia,
        'planilha_mensal': planilha_mensal,
        'planilha_export_json': json.dumps(planilha_export_data),
        'resumo_mes': {
            'total_colacao': total_colacao,
            'total_almoco': total_almoco,
            'total_lanche': total_lanche,
            'total_jantar': total_jantar,
            'total_geral': total_geral_refeicoes,
            'dias_registrados': dias_registrados,
            'dias_uteis_mes': dias_uteis_mes,
            'media_colacao': round(total_colacao / div_media, 1) if dias_registrados else 0,
            'media_almoco': round(total_almoco / div_media, 1) if dias_registrados else 0,
            'media_lanche': round(total_lanche / div_media, 1) if dias_registrados else 0,
            'media_jantar': round(total_jantar / div_media, 1) if dias_registrados else 0,
        },
    }
    return render(request, 'core/nutricao.html', context)


@login_required
@require_POST
def salvar_nutricao_api(request):
    """Salva ou atualiza a contagem diária das 4 refeições (Colação, Almoço, Lanche, Jantar)."""
    try:
        if request.content_type and 'application/json' in request.content_type:
            data = json.loads(request.body or '{}')
        else:
            data = request.POST

        data_str = (data.get('data') or '').strip()
        if not data_str:
            return JsonResponse({'success': False, 'error': 'Data é obrigatória.'}, status=400)

        try:
            target_date = datetime.strptime(data_str, '%Y-%m-%d').date()
        except ValueError:
            return JsonResponse({'success': False, 'error': 'Formato de data inválido.'}, status=400)

        # Verifica feriado/recesso geral (mesmo calendário das chamadas)
        feriado_dia = get_dia_nao_letivo(target_date, turma=None)
        if feriado_dia:
            return JsonResponse({
                'success': False,
                'error': (
                    f'Indisponibilidade de funcionamento da creche: {target_date.strftime("%d/%m/%Y")} '
                    f'está classificado como {feriado_dia.get_tipo_display()} ({feriado_dia.descricao}). '
                    f'Não é permitido registrar refeições em feriados/recessos.'
                )
            }, status=400)

        def parse_non_neg_int(val):
            try:
                v = int(str(val).strip() or 0)
                return max(0, v)
            except (ValueError, TypeError):
                return 0

        colacao = parse_non_neg_int(data.get('colacao', 0))
        almoco = parse_non_neg_int(data.get('almoco', 0))
        lanche = parse_non_neg_int(data.get('lanche', 0))
        jantar = parse_non_neg_int(data.get('jantar', 0))
        observacao = (data.get('observacao') or '').strip()

        reg = RegistroNutricao.objects.filter(data=target_date).first()
        if reg:
            reg.colacao = colacao
            reg.almoco = almoco
            reg.lanche = lanche
            reg.jantar = jantar
            reg.observacao = observacao
            reg.modificado_por = request.user
            if not reg.registrado_por_id:
                reg.registrado_por = request.user
            reg.save()
        else:
            reg = RegistroNutricao.objects.create(
                data=target_date,
                colacao=colacao,
                almoco=almoco,
                lanche=lanche,
                jantar=jantar,
                observacao=observacao,
                registrado_por=request.user,
            )

        return JsonResponse({
            'success': True,
            'message': f'Contagem de refeições do dia {target_date.strftime("%d/%m/%Y")} salva com sucesso! (Total: {reg.total_dia} refeições)',
            'registro': {
                'id': reg.id,
                'data': reg.data.isoformat(),
                'colacao': reg.colacao,
                'almoco': reg.almoco,
                'lanche': reg.lanche,
                'jantar': reg.jantar,
                'total_dia': reg.total_dia,
                'observacao': reg.observacao,
            }
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Erro ao salvar contagem: {str(e)}'}, status=500)


@login_required
@require_POST
def excluir_nutricao_api(request):
    """Remove a contagem de refeições de uma data específica."""
    try:
        if request.content_type and 'application/json' in request.content_type:
            data = json.loads(request.body or '{}')
        else:
            data = request.POST

        data_str = (data.get('data') or '').strip()
        target_date = datetime.strptime(data_str, '%Y-%m-%d').date()
        deleted, _ = RegistroNutricao.objects.filter(data=target_date).delete()
        if deleted:
            return JsonResponse({
                'success': True,
                'message': f'Registro de nutrição do dia {target_date.strftime("%d/%m/%Y")} removido com sucesso.'
            })
        return JsonResponse({'success': False, 'error': 'Nenhum registro encontrado para esta data.'}, status=404)
    except Exception as e:
        return JsonResponse({'success': False, 'error': f'Erro ao excluir registro: {str(e)}'}, status=500)


@login_required
def exportar_nutricao_csv(request):
    """
    Exporta a planilha mensal de contagem de refeições (Colação, Almoço, Lanche e Jantar)
    em formato CSV (UTF-8 com BOM, compatível com Excel) para conferência com a Nota Fiscal.
    """
    today = timezone.localdate()
    try:
        year = int(request.GET.get('year', today.year))
        month = int(request.GET.get('month', today.month))
        if not (1 <= month <= 12):
            month = today.month
    except (ValueError, TypeError):
        year, month = today.year, today.month

    num_days = calendar.monthrange(year, month)[1]
    first_day = date(year, month, 1)
    last_day = date(year, month, num_days)

    dias_nao_letivos = DiaNaoLetivo.objects.filter(
        turma__isnull=True,
        data_inicio__lte=last_day,
        data_fim__gte=first_day
    )
    feriados_map = {}
    for fer in dias_nao_letivos:
        c = max(fer.data_inicio, first_day)
        e = min(fer.data_fim, last_day)
        while c <= e:
            feriados_map[c] = fer
            c += timedelta(days=1)

    regs_map = {
        r.data: r for r in RegistroNutricao.objects.filter(data__gte=first_day, data__lte=last_day)
    }

    filename = f"planilha_nutricao_refeicoes_{year}_{month:02d}.csv"
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response.write('\ufeff')

    writer = csv.writer(response, delimiter=';')
    writer.writerow([f'PLANILHA MENSAL DE NUTRICAO - CONFERENCIA NOTA FISCAL ({MONTH_NAMES_PT[month].upper()} / {year})'])
    writer.writerow([])
    writer.writerow(['Data', 'Dia da Semana', 'Colacao', 'Almoco', 'Lanche', 'Jantar', 'Total do Dia', 'Situacao / Observacao'])

    tot_col = tot_alm = tot_lan = tot_jan = 0
    for d_num in range(1, num_days + 1):
        d_obj = date(year, month, d_num)
        fer = feriados_map.get(d_obj)
        reg = None if fer else regs_map.get(d_obj)
        if d_obj.weekday() >= 5 and not reg:
            continue

        if fer:
            writer.writerow([
                d_obj.strftime('%d/%m/%Y'),
                WEEKDAY_NAMES_PT[d_obj.weekday()],
                '-', '-', '-', '-', '-',
                f'FERIADO / RECESSO: {fer.descricao}'
            ])
        elif reg:
            tot_col += reg.colacao
            tot_alm += reg.almoco
            tot_lan += reg.lanche
            tot_jan += reg.jantar
            writer.writerow([
                d_obj.strftime('%d/%m/%Y'),
                WEEKDAY_NAMES_PT[d_obj.weekday()],
                reg.colacao,
                reg.almoco,
                reg.lanche,
                reg.jantar,
                reg.total_dia,
                reg.observacao or ''
            ])
        else:
            writer.writerow([
                d_obj.strftime('%d/%m/%Y'),
                WEEKDAY_NAMES_PT[d_obj.weekday()],
                0, 0, 0, 0, 0,
                'Sem contagem lancada'
            ])

    writer.writerow([])
    writer.writerow([
        'TOTAL MENSAL (CONFERENCIA NF)',
        f'{MONTH_NAMES_PT[month]}/{year}',
        tot_col,
        tot_alm,
        tot_lan,
        tot_jan,
        tot_col + tot_alm + tot_lan + tot_jan,
        'Soma total de refeicoes servidas no mes'
    ])
    return response

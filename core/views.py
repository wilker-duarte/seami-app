import csv
import json
import calendar
from datetime import datetime, date, timedelta
from django.shortcuts import render, redirect
from django.http import HttpResponse
from django.contrib.auth.decorators import login_required
from accounts.permissions import diretor_required


from django.utils import timezone
from django.db.models import Count, Q, Sum
from presencas.models import (
    Turma, Aluno, RegistroPresenca, StatusPresenca,
    DiarioDeClasse, OcorrenciaCaderno, TipoOcorrencia,
    RegistroAmamentacao, RegistroExtracao, AtendimentoEnfermaria, Orgao
)
from presencas.services import (
    get_novas_matriculas_periodo,
    get_radar_alunos_em_risco,
    get_matriculados_headcount_json,
    calcular_e_salvar_matriculados_headcount
)

MONTHS_PT = ['Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun', 'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez']
MONTH_NAMES_PT = [
    '', 'Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho',
    'Julho', 'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro'
]


def parse_date_str(val, default_date):
    """Converte com segurança strings de data (YYYY-MM-DD, DD/MM/YYYY, etc.) em objeto date."""
    if not val:
        return default_date
    if isinstance(val, date):
        return val
    val = str(val).strip()
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%Y/%m/%d'):
        try:
            return datetime.strptime(val, fmt).date()
        except ValueError:
            pass
    return default_date


def build_dashboard_context(request):
    """
    Constrói o dicionário de contexto completo do Dashboard Geral do SEAMI.
    """
    today = timezone.localdate()
    current_year = today.year

    date_start_str = request.GET.get('date_start')
    date_end_str = request.GET.get('date_end')
    classroom_filter = request.GET.get('classroom', '').strip()
    student_id_filter = request.GET.get('student_id', '').strip()
    preset = request.GET.get('preset', 'thisMonth')

    # Períodos de referência para presets
    num_days_this_month = calendar.monthrange(today.year, today.month)[1]
    this_month_start = date(today.year, today.month, 1)
    this_month_end = date(today.year, today.month, num_days_this_month)

    prev_m = today.month - 1 if today.month > 1 else 12
    prev_y = today.year if today.month > 1 else today.year - 1
    num_days_prev = calendar.monthrange(prev_y, prev_m)[1]
    last_month_start = date(prev_y, prev_m, 1)
    last_month_end = date(prev_y, prev_m, num_days_prev)

    if today.month <= 6:
        sem_start = date(current_year, 1, 1)
        sem_end = date(current_year, 6, 30)
    else:
        sem_start = date(current_year, 7, 1)
        sem_end = date(current_year, 12, 31)

    year_start = date(current_year, 1, 1)
    year_end = date(current_year, 12, 31)

    if preset == 'today':
        preset_start, preset_end = today, today
    elif preset == 'lastMonth':
        preset_start, preset_end = last_month_start, last_month_end
    elif preset == 'semester':
        preset_start, preset_end = sem_start, sem_end
    elif preset == 'year':
        preset_start, preset_end = year_start, year_end
    else:
        preset_start, preset_end = this_month_start, this_month_end

    if not date_start_str or not date_end_str:
        date_start = preset_start
        date_end = preset_end
    else:
        date_start = parse_date_str(date_start_str, preset_start)
        date_end = parse_date_str(date_end_str, preset_end)

    # Sincroniza o preset conforme as datas
    if date_start == today and date_end == today:
        preset = 'today'
    elif date_start == this_month_start and date_end == this_month_end:
        preset = 'thisMonth'
    elif date_start == last_month_start and date_end == last_month_end:
        preset = 'lastMonth'
    elif date_start == sem_start and date_end == sem_end:
        preset = 'semester'
    elif date_start == year_start and date_end == year_end:
        preset = 'year'
    else:
        preset = 'custom'

    # Sincroniza alunos cujo desligamento já ocorreu para ativo=False
    Aluno.objects.filter(ativo=True, data_desligamento__lte=today).update(ativo=False)

    is_professor = request.user.is_authenticated and getattr(request.user, 'is_professor', False)
    if is_professor:
        turmas_qs = request.user.turmas_como_professor.filter(ativo=True).prefetch_related('professores', 'auxiliares').order_by('nome')
        sem_turma_vinculada = not turmas_qs.exists()
        all_active_students_dropdown = Aluno.objects.ativos().filter(turma__in=turmas_qs).select_related('turma', 'orgao', 'orgao_responsavel', 'orgao_responsavel_2').order_by('nome')
        # Sanitiza classroom_filter para o professor
        valid_salas = [t.nome.lower() for t in turmas_qs]
        valid_ids = [str(t.id) for t in turmas_qs]
        if classroom_filter and classroom_filter.lower() not in valid_salas and classroom_filter not in valid_ids:
            classroom_filter = ''
    else:
        turmas_qs = Turma.objects.filter(ativo=True).prefetch_related('professores', 'auxiliares').order_by('nome')
        sem_turma_vinculada = False
        all_active_students_dropdown = Aluno.objects.ativos().select_related('turma', 'orgao', 'orgao_responsavel', 'orgao_responsavel_2').order_by('nome')

    # Base de alunos COM MATRÍCULA ATIVA (nunca contabiliza crianças desativadas / desligadas)
    alunos_ativos_atuais_qs = Aluno.objects.ativos().select_related(
        'turma', 'orgao', 'orgao_responsavel', 'orgao_responsavel_2'
    ).order_by('nome')
    if is_professor:
        if sem_turma_vinculada:
            alunos_ativos_atuais_qs = alunos_ativos_atuais_qs.none()
        else:
            alunos_ativos_atuais_qs = alunos_ativos_atuais_qs.filter(turma__in=turmas_qs)

    # Base de alunos matriculados DENTRO DO PERÍODO FILTRADO (usado exclusivamente no card
    # "Máxima de Alunos no Período", que soma ativos + novos + desligados no período):
    effective_date_end = min(date_end, today)
    if date_start > today:
        alunos_periodo_qs = Aluno.objects.none()
    else:
        filtro_periodo_alunos = (
            (Q(data_entrada__isnull=True) | Q(data_entrada__lte=effective_date_end)) &
            (
                (Q(ativo=True) & (Q(data_desligamento__isnull=True) | Q(data_desligamento__gte=date_start))) |
                (Q(data_desligamento__isnull=False) & Q(data_desligamento__gte=date_start)) |
                (Q(data_entrada__isnull=False) & Q(data_entrada__gte=date_start) & Q(data_entrada__lte=effective_date_end))
            )
        )
        alunos_periodo_qs = Aluno.objects.filter(filtro_periodo_alunos).select_related(
            'turma', 'orgao', 'orgao_responsavel', 'orgao_responsavel_2'
        ).order_by('nome')
    if is_professor:
        if sem_turma_vinculada:
            alunos_periodo_qs = alunos_periodo_qs.none()
        else:
            alunos_periodo_qs = alunos_periodo_qs.filter(turma__in=turmas_qs)

    # Somente crianças com matrícula ativa (para Total Geral, Salas, Órgãos e modais de ativos)
    all_active_students = alunos_ativos_atuais_qs

    # Filtro adicional de sala e criança para o card "Total Geral de Alunos" (somente matrículas ativas)
    alunos_card_ativos_qs = alunos_ativos_atuais_qs
    alunos_card_total_qs = alunos_periodo_qs
    if classroom_filter:
        c_clean_top = classroom_filter.replace('Sala', '').replace('sala', '').strip()
        q_room_top = (
            Q(turma__nome__iexact=classroom_filter) |
            Q(turma__nome__iexact=c_clean_top) |
            Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )
        alunos_card_ativos_qs = alunos_card_ativos_qs.filter(q_room_top)
        alunos_card_total_qs = alunos_card_total_qs.filter(q_room_top)
    if student_id_filter and str(student_id_filter).isdigit():
        alunos_card_ativos_qs = alunos_card_ativos_qs.filter(id=int(student_id_filter))
        alunos_card_total_qs = alunos_card_total_qs.filter(id=int(student_id_filter))

    total_alunos_ativos = alunos_card_ativos_qs.count()

    # Quantidade máxima acumulada de alunos matriculados no período (ativos + novos + desligados)
    alunos_card_total_list = list(alunos_card_total_qs)
    total_alunos_periodo_acumulado = len(alunos_card_total_list)
    alunos_periodo_ativos_count = 0
    alunos_periodo_novos_count = 0
    alunos_periodo_desligados_count = 0
    alunos_periodo_modal_list = []
    for al_p in alunos_card_total_list:
        is_novo_p = bool(al_p.data_entrada and date_start <= al_p.data_entrada <= date_end)
        is_desl_p = bool(al_p.data_desligamento and date_start <= al_p.data_desligamento <= date_end)
        if is_novo_p:
            alunos_periodo_novos_count += 1
        if is_desl_p:
            alunos_periodo_desligados_count += 1
        if not is_desl_p and (al_p.ativo or (al_p.data_desligamento and al_p.data_desligamento > date_end)):
            alunos_periodo_ativos_count += 1

        if is_novo_p and is_desl_p:
            status_p_label = 'Novo & Desligado'
            status_p_tipo = 'desligado'
        elif is_desl_p:
            status_p_label = f"Desligado ({al_p.data_desligamento.strftime('%d/%m/%Y')})"
            status_p_tipo = 'desligado'
        elif is_novo_p:
            status_p_label = f"Novo ({al_p.data_entrada.strftime('%d/%m/%Y')})"
            status_p_tipo = 'novo'
        else:
            status_p_label = 'Ativo no período'
            status_p_tipo = 'ativo'

        alunos_periodo_modal_list.append({
            'id': al_p.id,
            'nome': al_p.nome,
            'turma_nome': al_p.turma.nome if al_p.turma else 'Geral',
            'turno_display': al_p.get_turno_display() if al_p.turno else 'Integral',
            'orgao_sigla': al_p.orgao.sigla if al_p.orgao and al_p.orgao.sigla else (al_p.orgao.nome if al_p.orgao else ''),
            'data_entrada_fmt': al_p.data_entrada.strftime('%d/%m/%Y') if al_p.data_entrada else '-',
            'data_desligamento_fmt': al_p.data_desligamento.strftime('%d/%m/%Y') if al_p.data_desligamento else '',
            'status_label': status_p_label,
            'status_tipo': status_p_tipo,
        })

    # =========================================================================
    # 1. RESUMO GERAL DO PERÍODO (NOVAS MATRÍCULAS E DESLIGAMENTOS)
    # =========================================================================
    novas_matriculas_qs = Aluno.objects.filter(
        data_entrada__range=(date_start, date_end)
    ).select_related('turma').order_by('-data_entrada')
    if is_professor:
        novas_matriculas_qs = novas_matriculas_qs.filter(turma__in=turmas_qs)
    if classroom_filter:
        novas_matriculas_qs = novas_matriculas_qs.filter(
            Q(turma__nome__iexact=classroom_filter) | Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )
    novas_matriculas_count = novas_matriculas_qs.count()

    desligamentos_qs = Aluno.objects.filter(
        data_desligamento__range=(date_start, date_end)
    ).select_related('turma').order_by('-data_desligamento')
    if is_professor:
        desligamentos_qs = desligamentos_qs.filter(turma__in=turmas_qs)
    if classroom_filter:
        desligamentos_qs = desligamentos_qs.filter(
            Q(turma__nome__iexact=classroom_filter) | Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )
    desligamentos_count = desligamentos_qs.count()

    # Paleta de Estilos das Salas
    cores_salas = {
        'amizade': {'bg': '#f5f3ff', 'color': '#7c3aed', 'border': '#ddd6fe', 'emoji': '🎨', 'age': '6 a 12 meses', 'bg_icon': '#ede9fe', 'color_val': '#6d28d9', 'color_foot': '#7c3aed'},
        'união': {'bg': '#fffbeb', 'color': '#d97706', 'border': '#fde68a', 'emoji': '🤝', 'age': '12 a 18 meses', 'bg_icon': '#fef3c7', 'color_val': '#b45309', 'color_foot': '#d97706'},
        'uniao': {'bg': '#fffbeb', 'color': '#d97706', 'border': '#fde68a', 'emoji': '🤝', 'age': '12 a 18 meses', 'bg_icon': '#fef3c7', 'color_val': '#b45309', 'color_foot': '#d97706'},
        'felicidade': {'bg': '#fdf2f8', 'color': '#db2777', 'border': '#fbcfe8', 'emoji': '✨', 'age': '18 a 24 meses', 'bg_icon': '#fce7f3', 'color_val': '#be185d', 'color_foot': '#db2777'},
        'carinho': {'bg': '#ecfdf5', 'color': '#059669', 'border': '#a7f3d0', 'emoji': '🧸', 'age': '24 a 30 meses', 'bg_icon': '#d1fae5', 'color_val': '#047857', 'color_foot': '#059669'},
        'alegria': {'bg': '#eff6ff', 'color': '#2563eb', 'border': '#bfdbfe', 'emoji': '👶', 'age': '30 a 36 meses', 'bg_icon': '#dbeafe', 'color_val': '#1d4ed8', 'color_foot': '#2563eb'},
    }

    salas_cards_data = []
    for t in turmas_qs:
        nome_lower = t.nome.lower().strip()
        style = cores_salas.get(nome_lower, {
            'bg': '#f1f5f9', 'color': '#475569', 'border': '#cbd5e1',
            'emoji': '🏫', 'age': t.faixa_etaria, 'bg_icon': '#f1f5f9',
            'color_val': '#334155', 'color_foot': '#64748b'
        })
        alunos_turma = t.alunos.ativos().order_by('nome')
        count_turma = alunos_turma.count()
        deslig_turma = desligamentos_qs.filter(turma=t).count()

        salas_cards_data.append({
            'turma': t,
            'nome': t.nome,
            'id': t.id,
            'etapa': style.get('age', t.faixa_etaria),
            'emoji': style['emoji'],
            'bg': style['bg'],
            'bg_icon': style['bg_icon'],
            'color': style['color'],
            'color_val': style['color_val'],
            'color_foot': style['color_foot'],
            'border': style['border'],
            'count': count_turma,
            'total_alunos': count_turma,
            'desligamentos_count': deslig_turma,
            'alunos_list': alunos_turma,
            'professores_display': t.get_professores_display() or 'Nenhum professor vinculado',
            'auxiliares_display': t.get_auxiliares_display() or 'Nenhum auxiliar vinculado',
            'professores_list': [p.get_full_name() or p.username for p in t.professores.all()],
            'auxiliares_list': [a.get_full_name() or a.username for a in t.auxiliares.all()],
        })

    # Ordenação estrita das salas conforme solicitado: Amizade, União, Felicidade, Carinho, Alegria
    ordem_salas_map = {
        'amizade': 1,
        'união': 2,
        'uniao': 2,
        'felicidade': 3,
        'carinho': 4,
        'alegria': 5,
    }
    salas_cards_data.sort(key=lambda s: ordem_salas_map.get(s['nome'].lower().strip(), 99))

    # =========================================================================
    # 2. CONTROLE DE FREQUÊNCIA E PRESENÇAS DO PERÍODO (DIAS ÚTEIS)
    # =========================================================================
    registros_qs = RegistroPresenca.objects.filter(
        data__gte=date_start,
        data__lte=date_end,
        data__week_day__in=[2, 3, 4, 5, 6]
    ).filter(
        Q(data__lte=today) | Q(diario_classe__isnull=False) | Q(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL])
    )
    if is_professor:
        registros_qs = registros_qs.filter(turma__in=turmas_qs)
    if classroom_filter:
        c_clean = classroom_filter.replace('Sala', '').replace('sala', '').strip()
        registros_qs = registros_qs.filter(
            Q(turma__nome__iexact=classroom_filter) |
            Q(turma__nome__iexact=c_clean) |
            Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )
    if student_id_filter:
        registros_qs = registros_qs.filter(aluno_id=student_id_filter)

    # Filtra apenas dias que efetivamente tiveram chamada lançada (se houver)
    datas_chamada_efetiva_dash = set(
        registros_qs.filter(
            Q(diario_classe__isnull=False) | Q(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL])
        ).values_list('data', flat=True)
    )
    if datas_chamada_efetiva_dash:
        registros_qs = registros_qs.filter(data__in=datas_chamada_efetiva_dash)

    # =========================================================================
    # 2. CONTROLE DE FREQUÊNCIA (CHAMADA DIÁRIA - REGISTROPRESENCA)
    # =========================================================================
    total_presencas = registros_qs.filter(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL]).count()
    total_faltas_injust = registros_qs.filter(status=StatusPresenca.AUSENTE).count()
    total_justificadas = registros_qs.filter(status=StatusPresenca.JUSTIFICADO).count()
    total_faltas = total_faltas_injust + total_justificadas
    total_registros = total_presencas + total_faltas

    assiduidade_rate = round((total_presencas / total_registros) * 100) if total_registros > 0 else 100

    # =========================================================================
    # 3. OCORRÊNCIAS DO CADERNO SEAMI NO PERÍODO (OCORRENCIACADERNO)
    # =========================================================================
    oc_qs = OcorrenciaCaderno.objects.filter(
        data__gte=date_start,
        data__lte=date_end
    )
    if is_professor:
        oc_qs = oc_qs.filter(turma__in=turmas_qs)
    if classroom_filter:
        oc_qs = oc_qs.filter(
            Q(turma__nome__iexact=classroom_filter) | Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )
    if student_id_filter:
        oc_qs = oc_qs.filter(aluno_id=student_id_filter)

    # Faltas registradas no Caderno SEAMI
    caderno_faltas_qs = oc_qs.filter(tipo=TipoOcorrencia.FALTA)
    caderno_faltas_count = caderno_faltas_qs.count()
    caderno_faltas_justificadas = caderno_faltas_qs.filter(justificado=True).count()
    caderno_faltas_injustificadas = caderno_faltas_qs.filter(justificado=False).count()

    # Atestados Médicos no Caderno SEAMI
    atestados_count = oc_qs.filter(tipo=TipoOcorrencia.ATESTADO).count()
    atest_qs_all = OcorrenciaCaderno.objects.filter(tipo=TipoOcorrencia.ATESTADO)
    if is_professor:
        atest_qs_all = atest_qs_all.filter(turma__in=turmas_qs)
    if classroom_filter:
        atest_qs_all = atest_qs_all.filter(
            Q(turma__nome__iexact=classroom_filter) | Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )
    if student_id_filter:
        atest_qs_all = atest_qs_all.filter(aluno_id=student_id_filter)

    atestados_ativos_periodo = atest_qs_all.filter(
        data__lte=date_end
    ).exclude(
        data_fim__lt=date_start
    ).count()

    # Atrasos e Minutos Acumulados (> 08:00)
    atrasos_qs = oc_qs.filter(tipo=TipoOcorrencia.ATRASO)
    delays_count = atrasos_qs.count()
    delays_minutes = 0
    for a in atrasos_qs:
        if a.horario:
            diff = (a.horario.hour * 60 + a.horario.minute) - (8 * 60)
            if diff > 0:
                delays_minutes += diff
        else:
            delays_minutes += 20

    # Saídas Antecipadas
    saidas_qs = oc_qs.filter(tipo=TipoOcorrencia.SAIDA)
    saidas_count = saidas_qs.count()
    saidas_retornos = saidas_qs.filter(retorna=True).count()

    # Espaço Materno: Sala de Amamentação (RegistroAmamentacao) e Sala de Extração (RegistroExtracao)
    amam_reg_qs = RegistroAmamentacao.objects.filter(
        data__gte=date_start,
        data__lte=date_end
    )
    extr_reg_qs = RegistroExtracao.objects.filter(
        data__gte=date_start,
        data__lte=date_end
    )
    if is_professor or student_id_filter or classroom_filter:
        amam_reg_qs = amam_reg_qs.none()
        extr_reg_qs = extr_reg_qs.none()

    amamentacao_sum_qty = amam_reg_qs.aggregate(total=Sum('quantidade'))['total'] or 0
    amamentacao_count = amamentacao_sum_qty
    amamentacao_dias_count = amam_reg_qs.count()
    amamentacao_avg = round(amamentacao_count / amamentacao_dias_count, 1) if amamentacao_dias_count > 0 else 0

    extracao_sum_qty = extr_reg_qs.aggregate(total=Sum('quantidade'))['total'] or 0
    extracao_count = extracao_sum_qty
    extracao_dias_count = extr_reg_qs.count()
    extracao_avg = round(extracao_count / extracao_dias_count, 1) if extracao_dias_count > 0 else 0

    espaco_materno_count = amamentacao_count + extracao_count
    espaco_materno_dias_count = len(set(amam_reg_qs.values_list('data', flat=True)) | set(extr_reg_qs.values_list('data', flat=True)))


    students_json_list = []
    for s in all_active_students:
        students_json_list.append({
            'id': s.id,
            'name': s.nome,
            'nome': s.nome,
            'classroom': s.turma.nome if s.turma else 'Geral',
            'turma_nome': s.turma.nome if s.turma else 'Geral',
            'turma_id': s.turma.id if s.turma else None,
            'entry_date': s.data_entrada.isoformat() if s.data_entrada else '',
            'shift': s.turno,
            'turno': s.turno,
            'turno_display': s.get_turno_display(),
            'has_acompanhamento': s.has_acompanhamento,
            'acompanhamento_obs': s.acompanhamento_obs,
            'orgao_nome': s.orgao.nome if s.orgao else '',
            'orgao_sigla': s.orgao.sigla if s.orgao else '',
            'orgao_display': s.orgao_display,
            'orgao_responsavel_nome': s.orgao_responsavel.nome if s.orgao_responsavel else '',
            'orgao_responsavel_sigla': s.orgao_responsavel.sigla if s.orgao_responsavel else '',
            'orgao_responsavel_display': s.orgao_responsavel_display,
            'orgao_responsavel_2_nome': s.orgao_responsavel_2.nome if s.orgao_responsavel_2 else '',
            'orgao_responsavel_2_sigla': s.orgao_responsavel_2.sigla if s.orgao_responsavel_2 else '',
            'orgao_responsavel_2_display': s.orgao_responsavel_2_display,
        })

    # Gráficos Analíticos
    chart1_labels = ['Amizade', 'União', 'Felicidade', 'Carinho', 'Alegria']
    chart1_data = [92, 88, 94, 90, 89]
    chart2_labels = ['01/08', '05/08', '10/08', '15/08', '20/08', '25/08', '30/08']
    chart2_presentes = [112, 114, 110, 115, 118, 116, 117]
    # =========================================================================
    # 3. GRÁFICOS DO MÓDULO I: CONTROLE DE FREQUÊNCIA
    # =========================================================================
    # 1. Taxa de Assiduidade por Sala (Bar)
    if is_professor:
        classrooms_list = [t.nome for t in turmas_qs]
    else:
        classrooms_list = ['Alegria', 'Carinho', 'União', 'Amizade', 'Felicidade']
    chart1_labels = classrooms_list
    chart1_data = []
    for c_name in classrooms_list:
        if classroom_filter and c_name.lower() != classroom_filter.lower():
            chart1_data.append(0)
            continue
        c_regs = registros_qs.filter(turma__nome__iexact=c_name)
        c_active = c_regs.filter(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL, StatusPresenca.AUSENTE, StatusPresenca.JUSTIFICADO]).count()
        c_pres = c_regs.filter(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL]).count()
        c_rate = round((c_pres / c_active) * 100) if c_active > 0 else 100
        chart1_data.append(c_rate)

    # 2. Evolução Diária da Frequência (Line Area)
    chart2_labels = []
    chart2_presentes = []
    chart2_faltas = []
    cur_day = date_start
    while cur_day <= date_end:
        day_regs = registros_qs.filter(data=cur_day)
        day_p = day_regs.filter(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL]).count()
        day_f = day_regs.filter(Q(status=StatusPresenca.AUSENTE) | Q(status=StatusPresenca.JUSTIFICADO)).count()
        if day_regs.exists():
            chart2_labels.append(cur_day.strftime('%d/%m'))
            chart2_presentes.append(day_p)
            chart2_faltas.append(day_f)
        cur_day += timedelta(days=1)

    if not chart2_labels:
        chart2_labels = [f"{d:02d}/08" for d in range(1, 32)]
        chart2_presentes = [0] * len(chart2_labels)
        chart2_faltas = [0] * len(chart2_labels)

    # -------------------------------------------------------------------------
    # RANKINGS COMPLETOS DE FALTAS, ATRASOS E ATESTADOS (CADERNO SEAMI)
    # -------------------------------------------------------------------------
    # 7. Faltas por Aluno no Período (Caderno SEAMI)
    faltas_by_student = {}
    for o in oc_qs.filter(tipo=TipoOcorrencia.FALTA):
        if not o.aluno:
            continue
        s_id = o.aluno_id
        if s_id not in faltas_by_student:
            faltas_by_student[s_id] = {
                'id': s_id,
                'name': o.aluno.nome,
                'classroom': o.turma.nome if o.turma else (o.aluno.turma.nome if o.aluno.turma else 'Geral'),
                'justified': 0,
                'unjustified': 0,
                'total': 0,
                'has_acompanhamento': o.aluno.has_acompanhamento,
                'acompanhamento_obs': o.aluno.acompanhamento_obs or '',
            }
        if o.justificado:
            faltas_by_student[s_id]['justified'] += 1
        else:
            faltas_by_student[s_id]['unjustified'] += 1
        faltas_by_student[s_id]['total'] += 1

    ranking_faltas = sorted(faltas_by_student.values(), key=lambda x: x['total'], reverse=True)
    top15_faltas = ranking_faltas[:15]
    chart7_labels = [s['name'] for s in top15_faltas] or ['Nenhum registro']
    chart7_just = [s['justified'] for s in top15_faltas] or [0]
    chart7_unjust = [s['unjustified'] for s in top15_faltas] or [0]

    # 8. Atrasos por Aluno no Período (Caderno SEAMI)
    atrasos_by_student = {}
    for o in oc_qs.filter(tipo=TipoOcorrencia.ATRASO):
        if not o.aluno:
            continue
        s_id = o.aluno_id
        if s_id not in atrasos_by_student:
            atrasos_by_student[s_id] = {
                'id': s_id,
                'name': o.aluno.nome,
                'classroom': o.turma.nome if o.turma else (o.aluno.turma.nome if o.aluno.turma else 'Geral'),
                'justified': 0,
                'unjustified': 0,
                'total': 0,
                'has_acompanhamento': o.aluno.has_acompanhamento,
                'acompanhamento_obs': o.aluno.acompanhamento_obs or '',
            }
        if o.justificado:
            atrasos_by_student[s_id]['justified'] += 1
        else:
            atrasos_by_student[s_id]['unjustified'] += 1
        atrasos_by_student[s_id]['total'] += 1

    ranking_atrasos = sorted(atrasos_by_student.values(), key=lambda x: x['total'], reverse=True)
    top15_atrasos = ranking_atrasos[:15]
    chart8_labels = [s['name'] for s in top15_atrasos] or ['Nenhum registro']
    chart8_just = [s['justified'] for s in top15_atrasos] or [0]
    chart8_unjust = [s['unjustified'] for s in top15_atrasos] or [0]

    # 9. Atestados Médicos por Aluno no Período (Caderno SEAMI)
    atestados_by_student = {}
    for o in oc_qs.filter(tipo=TipoOcorrencia.ATESTADO):
        if not o.aluno:
            continue
        s_id = o.aluno_id
        if s_id not in atestados_by_student:
            atestados_by_student[s_id] = {
                'id': s_id,
                'name': o.aluno.nome,
                'classroom': o.turma.nome if o.turma else (o.aluno.turma.nome if o.aluno.turma else 'Geral'),
                'justified': 0,
                'unjustified': 0,
                'total': 0,
                'has_acompanhamento': o.aluno.has_acompanhamento,
                'acompanhamento_obs': o.aluno.acompanhamento_obs or '',
            }
        atestados_by_student[s_id]['total'] += 1

    ranking_atestados = sorted(atestados_by_student.values(), key=lambda x: x['total'], reverse=True)
    top15_atestados = ranking_atestados[:15]
    chart9_labels = [s['name'] for s in top15_atestados] or ['Nenhum registro']
    chart9_data = [s['total'] for s in top15_atestados] or [0]

    # =========================================================================
    # 4. GRÁFICOS DO MÓDULO II: CADERNO DE REGISTROS SEAMI
    # =========================================================================
    # Volume de Atrasos Mensal (Line - Últimos 6 meses)
    chart3_labels = []
    chart3_data = []
    for i in range(5, -1, -1):
        m_calc = today.month - i
        y_calc = today.year
        if m_calc <= 0:
            m_calc += 12
            y_calc -= 1
        chart3_labels.append(f"{MONTHS_PT[m_calc - 1]}/{str(y_calc)[-2:]}")
        m_delays = OcorrenciaCaderno.objects.filter(
            tipo=TipoOcorrencia.ATRASO,
            data__year=y_calc,
            data__month=m_calc
        )
        if is_professor:
            m_delays = m_delays.filter(turma__in=turmas_qs)
        if classroom_filter:
            m_delays = m_delays.filter(Q(turma__nome__iexact=classroom_filter) | Q(turma_id=classroom_filter if classroom_filter.isdigit() else None))
        if student_id_filter:
            m_delays = m_delays.filter(aluno_id=student_id_filter)
        chart3_data.append(m_delays.count())

    # Distribuição de Ocorrências (Donut)
    chart4_labels = ['Faltas', 'Atestados Médicos', 'Atrasos', 'Saídas Antecipadas', 'Espaço Materno']
    chart4_data = [
        caderno_faltas_count,
        atestados_count,
        delays_count,
        saidas_count,
        espaco_materno_count
    ]

    # Crianças com Mais Ocorrências no Caderno (Horizontal Bar)
    top_oc_alunos = (
        oc_qs.values('aluno__nome')
        .annotate(total=Count('id'))
        .order_by('-total')[:10]
    )
    chart5_labels = [i['aluno__nome'] for i in top_oc_alunos] or ['Nenhuma ocorrência']
    chart5_data = [i['total'] for i in top_oc_alunos] or [0]

    # Série Diária do Espaço Materno (Sala de Amamentação & Sala de Extração)
    amam_by_date = {}
    for o in amam_reg_qs:
        d_key = o.data
        qty = o.quantidade if (o.quantidade is not None and o.quantidade > 0) else 1
        amam_by_date[d_key] = amam_by_date.get(d_key, 0) + qty

    extr_by_date = {}
    for o in extr_reg_qs:
        d_key = o.data
        qty = o.quantidade if (o.quantidade is not None and o.quantidade > 0) else 1
        extr_by_date[d_key] = extr_by_date.get(d_key, 0) + qty

    cur_d = date_start
    amam_labels = []
    amam_values = []
    extr_values = []
    amam_total_periodo = 0
    extr_total_periodo = 0
    while cur_d <= date_end:
        amam_labels.append(cur_d.strftime('%d/%m'))
        qty_day = amam_by_date.get(cur_d, 0)
        qty_extr = extr_by_date.get(cur_d, 0)
        amam_values.append(qty_day)
        extr_values.append(qty_extr)
        amam_total_periodo += qty_day
        extr_total_periodo += qty_extr
        cur_d += timedelta(days=1)

    # Consolidado Mês a Mês: Frequência vs Matriculados (Série Multiano 2019 a 2026)
    from presencas.services import get_historical_frequency_data
    hist_raw = get_historical_frequency_data()

    hist_by_year = {}
    available_years = set()

    for item in hist_raw:
        m_str = item.get('month', '')
        if not m_str:
            continue
        parts = m_str.split('-')
        y_str = parts[0]
        m_num = int(parts[1])
        available_years.add(int(y_str))
        if y_str not in hist_by_year:
            hist_by_year[y_str] = {m: {'present': 0, 'absent': 0, 'enrolled': 0} for m in range(1, 13)}
        enr = item.get('enrolled', 0)
        pres = item.get('present', 0)
        absent = max(0, enr - pres)
        hist_by_year[y_str][m_num] = {'present': pres, 'absent': absent, 'enrolled': enr}

    if '2026' not in hist_by_year:
        hist_by_year['2026'] = {m: {'present': 0, 'absent': 0, 'enrolled': 0} for m in range(1, 13)}
    # Sobrescreve ano 2026 com as médias calculadas reais de chamada (a partir de Ago/2026 quando sem filtro,
    # preservando a série histórica oficial de Jan a Jul/2026, idêntico ao Relatório do Caderno)
    mes_inicio_2026 = 1 if (is_professor or classroom_filter or student_id_filter) else 8
    for m in range(mes_inicio_2026, 13):
        import calendar as _cal
        _last_day = _cal.monthrange(2026, m)[1]
        start_m = date(2026, m, 1)
        end_m = date(2026, m, _last_day)

        alunos_m_base = Aluno.objects.all()
        if is_professor:
            alunos_m_base = alunos_m_base.filter(turma__in=turmas_qs)
        if classroom_filter:
            c_clean = classroom_filter.replace('Sala', '').replace('sala', '').strip()
            alunos_m_base = alunos_m_base.filter(
                Q(turma__nome__iexact=classroom_filter) |
                Q(turma__nome__iexact=c_clean) |
                Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
            )
        if student_id_filter:
            alunos_m_base = alunos_m_base.filter(id=student_id_filter)

        # Apenas dias úteis (Segunda a Sexta), ignorando ausências futuras sem diário lançado
        m_regs = RegistroPresenca.objects.filter(
            data__year=2026,
            data__month=m,
            data__week_day__in=[2, 3, 4, 5, 6]
        ).filter(
            Q(data__lte=today) | Q(diario_classe__isnull=False) | Q(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL])
        )
        if is_professor:
            m_regs = m_regs.filter(turma__in=turmas_qs)
        if classroom_filter:
            c_clean = classroom_filter.replace('Sala', '').replace('sala', '').strip()
            m_regs = m_regs.filter(
                Q(turma__nome__iexact=classroom_filter) |
                Q(turma__nome__iexact=c_clean) |
                Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
            )
        if student_id_filter:
            m_regs = m_regs.filter(aluno_id=student_id_filter)

        datas_chamada_efetiva_m = set(
            m_regs.filter(
                Q(diario_classe__isnull=False) | Q(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL])
            ).values_list('data', flat=True)
        )
        datas_chamada_m = datas_chamada_efetiva_m or set(m_regs.values_list('data', flat=True))
        dias_uteis_com_chamada = len(datas_chamada_m)

        if dias_uteis_com_chamada > 0:
            m_regs_validos = m_regs.filter(data__in=datas_chamada_m)
            max_enrolled_m = 0
            end_m_eff = min(end_m, today)
            for d_check in [d for d in sorted(list(datas_chamada_m)) if d <= today]:
                c_dia = alunos_m_base.filter(
                    Q(data_entrada__isnull=True) | Q(data_entrada__lte=d_check)
                ).filter(
                    Q(data_desligamento__isnull=True) | Q(data_desligamento__gte=d_check)
                ).count()
                c_chamada_dia = m_regs_validos.filter(
                    data=d_check,
                    status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL, StatusPresenca.AUSENTE, StatusPresenca.JUSTIFICADO]
                ).filter(
                    Q(aluno__data_entrada__isnull=True) | Q(aluno__data_entrada__lte=d_check)
                ).count()
                pico_d = max(c_dia, c_chamada_dia)
                if pico_d > max_enrolled_m:
                    max_enrolled_m = pico_d

            if max_enrolled_m == 0 and start_m <= today:
                max_enrolled_m = alunos_m_base.filter(
                    Q(data_entrada__isnull=True) | Q(data_entrada__lte=end_m_eff)
                ).filter(
                    Q(data_desligamento__isnull=True) | Q(data_desligamento__gte=start_m)
                ).count()

            p_count = m_regs_validos.filter(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL]).count()
            avg_p = round(p_count / dias_uteis_com_chamada)
            enr_val = max_enrolled_m
            avg_f = max(0, enr_val - avg_p)
            hist_by_year['2026'][m] = {'present': avg_p, 'absent': avg_f, 'enrolled': enr_val}
        elif is_professor or classroom_filter or student_id_filter:
            hist_by_year['2026'][m] = {'present': 0, 'absent': 0, 'enrolled': 0}

    if is_professor:
        hist_by_year = {'2026': hist_by_year.get('2026', {m: {'present': 0, 'absent': 0, 'enrolled': 0} for m in range(1, 13)})}
        available_years = {2026}

    sorted_years = sorted(list(available_years))
    year_charts_data = {}
    for y in sorted_years:
        y_str = str(y)
        data_y = hist_by_year.get(y_str, {})
        pres_list = [data_y.get(m, {}).get('present', 0) for m in range(1, 13)]
        abs_list = [data_y.get(m, {}).get('absent', 0) for m in range(1, 13)]
        year_charts_data[y_str] = {
            'labels': MONTHS_PT,
            'presentes': pres_list,
            'ausentes': abs_list
        }

    # Visão 'all' com todos os meses cronológicos
    all_months_labels = []
    all_months_presentes = []
    all_months_ausentes = []
    for y in sorted_years:
        y_str = str(y)
        data_y = hist_by_year.get(y_str, {})
        for m in range(1, 13):
            item = data_y.get(m, {})
            if y == 2026 and m > today.month and item.get('enrolled', 0) == 0:
                continue
            all_months_labels.append(f"{MONTHS_PT[m-1]}/{y_str[-2:]}")
            all_months_presentes.append(item.get('present', 0))
            all_months_ausentes.append(item.get('absent', 0))

    year_charts_data['all'] = {
        'labels': all_months_labels,
        'presentes': all_months_presentes,
        'ausentes': all_months_ausentes
    }

    # =========================================================================
    # 6. DADOS DO CALENDÁRIO DIÁRIO DE FREQUÊNCIA (TODOS OS MESES DISPONÍVEIS)
    # =========================================================================
    cal_regs = RegistroPresenca.objects.all()
    if is_professor:
        cal_regs = cal_regs.filter(turma__in=turmas_qs)
    if classroom_filter:
        c_clean = classroom_filter.replace('Sala', '').replace('sala', '').strip()
        cal_regs = cal_regs.filter(
            Q(turma__nome__iexact=classroom_filter) |
            Q(turma__nome__iexact=c_clean) |
            Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )
    if student_id_filter:
        cal_regs = cal_regs.filter(aluno_id=student_id_filter)

    cal_by_day = {}
    for d in cal_regs.values('data').annotate(
        p=Count('id', filter=Q(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL])),
        tot=Count('id', filter=Q(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL, StatusPresenca.AUSENTE, StatusPresenca.JUSTIFICADO]))
    ):
        d_iso = d['data'].isoformat()
        pct = round((d['p'] / d['tot']) * 100) if d['tot'] > 0 else 0
        cal_by_day[d_iso] = {
            'presentes': d['p'],
            'total': d['tot'],
            'taxa': pct
        }

    # =========================================================================
    # 7. HEADCOUNT MENSAL DE MATRICULADOS (ÚLTIMOS 6 MESES)
    # =========================================================================
    hist_map = {h['month']: h['enrolled'] for h in hist_raw if 'month' in h and 'enrolled' in h}
    matriculados_labels = []
    matriculados_data = []
    for i in range(5, -1, -1):
        m_calc = today.month - i
        y_calc = today.year
        if m_calc <= 0:
            m_calc += 12
            y_calc -= 1
        m_str = f"{y_calc}-{str(m_calc).zfill(2)}"
        matriculados_labels.append(f"{MONTHS_PT[m_calc - 1]}/{str(y_calc)[-2:]}")

        if not is_professor and m_str in hist_map and not classroom_filter and not student_id_filter:
            m_count = hist_map[m_str]
        else:
            last_d = calendar.monthrange(y_calc, m_calc)[1]
            start_of_month = date(y_calc, m_calc, 1)
            end_of_month = min(date(y_calc, m_calc, last_d), today)

            if start_of_month > today:
                m_count = 0
            else:
                qs_mat = Aluno.objects.filter(
                    Q(data_entrada__isnull=True) | Q(data_entrada__lte=end_of_month)
                ).filter(
                    Q(data_desligamento__isnull=True) | Q(data_desligamento__gte=start_of_month)
                )
                if is_professor:
                    qs_mat = qs_mat.filter(turma__in=turmas_qs)
                if classroom_filter:
                    qs_mat = qs_mat.filter(Q(turma__nome__iexact=classroom_filter) | Q(turma_id=classroom_filter if classroom_filter.isdigit() else None))
                m_count = qs_mat.count()
        matriculados_data.append(m_count)

    if is_professor:
        prof_turma_ids = set(turmas_qs.values_list('id', flat=True))
        prof_turma_names = set(turmas_qs.values_list('nome', flat=True))
        radar_risco = [
            r for r in get_radar_alunos_em_risco(limite_faltas=3)
            if r.get('turma_id') in prof_turma_ids or r.get('turma') in prof_turma_names
        ]
    else:
        radar_risco = get_radar_alunos_em_risco(limite_faltas=3)

    turmas_equipe_data = {}
    for s in salas_cards_data:
        turmas_equipe_data[s['nome'].lower().strip()] = {
            'nome': s['nome'],
            'professores': s['professores_display'],
            'auxiliares': s['auxiliares_display'],
            'professores_list': s['professores_list'],
            'auxiliares_list': s['auxiliares_list'],
        }

    # =========================================================================
    # 8. ESTATÍSTICAS E DISTRIBUIÇÃO POR ÓRGÃO (CENTRAL & CONVENIADOS) & RESPONSÁVEIS
    # =========================================================================
    all_orgaos = list(Orgao.objects.filter(ativo=True).order_by('-is_central', 'nome'))
    
    # Base de alunos ativos para estatísticas de órgãos (respeitando filtro de sala, se houver)
    alunos_orgao_qs = all_active_students
    if classroom_filter:
        alunos_orgao_qs = alunos_orgao_qs.filter(
            Q(turma__nome__iexact=classroom_filter) | Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )
    if student_id_filter:
        alunos_orgao_qs = alunos_orgao_qs.filter(id=student_id_filter)

    total_alunos_base = alunos_orgao_qs.count()

    from collections import defaultdict
    orgao_alunos_count = defaultdict(int)
    orgao_pais_count = defaultdict(int)
    total_alunos_com_orgao = 0
    total_responsaveis_computados = 0

    for al in alunos_orgao_qs:
        if al.orgao_id:
            orgao_alunos_count[al.orgao_id] += 1
            total_alunos_com_orgao += 1
        if al.orgao_responsavel_id:
            orgao_pais_count[al.orgao_responsavel_id] += 1
            total_responsaveis_computados += 1
        if al.orgao_responsavel_2_id:
            orgao_pais_count[al.orgao_responsavel_2_id] += 1
            total_responsaveis_computados += 1

    alunos_sem_orgao = max(0, total_alunos_base - total_alunos_com_orgao)

    orgao_palette = [
        '#2563eb', # TJ / Azul Royal
        '#7c3aed', # MP / Roxo Nobre
        '#059669', # DPE / Esmeralda
        '#d97706', # TCE / Âmbar
        '#dc2626', # AL / Vermelho
        '#0891b2', # SEDUC / Ciano
        '#db2777', # SES / Rosa
        '#4f46e5', # PREF / Índigo
        '#16a34a', # Verde
        '#ea580c', # Laranja
        '#0284c7', # Azul Celeste
        '#64748b', # Ardósia
    ]

    # Ordena órgãos pelo volume de alunos (decrescente) e depois por pais
    orgaos_sorted = sorted(
        all_orgaos,
        key=lambda o: (orgao_alunos_count.get(o.id, 0), orgao_pais_count.get(o.id, 0)),
        reverse=True
    )

    orgaos_ranking = []
    chart_orgaos_labels = []
    chart_orgaos_alunos = []
    chart_orgaos_pais = []
    chart_orgaos_colors = []

    for idx, org in enumerate(orgaos_sorted):
        c_alunos = orgao_alunos_count.get(org.id, 0)
        c_pais = orgao_pais_count.get(org.id, 0)
        pct = round((c_alunos / total_alunos_base) * 100, 1) if total_alunos_base > 0 else 0
        color = orgao_palette[idx % len(orgao_palette)]
        
        orgaos_ranking.append({
            'id': org.id,
            'nome': org.nome,
            'sigla': org.sigla or org.nome,
            'descricao': org.descricao or '',
            'is_central': org.is_central,
            'count_alunos': c_alunos,
            'pct_alunos': pct,
            'count_pais': c_pais,
            'color': color,
        })

        if c_alunos > 0 or c_pais > 0:
            chart_orgaos_labels.append(org.sigla or org.nome)
            chart_orgaos_alunos.append(c_alunos)
            chart_orgaos_pais.append(c_pais)
            chart_orgaos_colors.append(color)

    if alunos_sem_orgao > 0:
        pct_sem = round((alunos_sem_orgao / total_alunos_base) * 100, 1) if total_alunos_base > 0 else 0
        orgaos_ranking.append({
            'id': None,
            'nome': 'Sem Convênio Vinculado',
            'sigla': 'PARTICULAR/S.O.',
            'descricao': 'Alunos matriculados sem órgão conveniado associado',
            'count_alunos': alunos_sem_orgao,
            'pct_alunos': pct_sem,
            'count_pais': 0,
            'color': '#94a3b8',
        })
        chart_orgaos_labels.append('Sem Convênio')
        chart_orgaos_alunos.append(alunos_sem_orgao)
        chart_orgaos_pais.append(0)
        chart_orgaos_colors.append('#94a3b8')

    valid_orgaos_alunos = [x for x in orgaos_ranking if x['id'] is not None and x['count_alunos'] > 0]
    valid_orgaos_pais = [x for x in orgaos_ranking if x['id'] is not None and x['count_pais'] > 0]
    top_orgao_alunos = max(valid_orgaos_alunos, key=lambda x: x['count_alunos'], default=None)
    top_orgao_pais = max(valid_orgaos_pais, key=lambda x: x['count_pais'], default=None)
    total_orgaos_com_alunos = len(valid_orgaos_alunos)
    pct_cobertura_convenio = round((total_alunos_com_orgao / total_alunos_base) * 100, 1) if total_alunos_base > 0 else 0

    top_orgao_alunos_list = []
    if top_orgao_alunos and top_orgao_alunos.get('id'):
        top_id = top_orgao_alunos['id']
        top_orgao_alunos_list = list(
            alunos_orgao_qs.filter(orgao_id=top_id).select_related('turma', 'orgao').order_by('nome')
        )

    orgaos_stats = {
        'total_orgaos_com_alunos': total_orgaos_com_alunos,
        'total_orgaos_cadastrados': len(all_orgaos),
        'total_alunos_conveniados': total_alunos_com_orgao,
        'total_alunos_sem_orgao': alunos_sem_orgao,
        'total_pais_vinculados': total_responsaveis_computados,
        'pct_cobertura_convenio': pct_cobertura_convenio,
        'top_orgao_alunos': top_orgao_alunos,
        'top_orgao_pais': top_orgao_pais,
    }

    # =========================================================================
    # 9. MÓDULO III: DASHBOARD DE ENFERMAGEM NO PAINEL GERAL
    # =========================================================================
    enf_qs = AtendimentoEnfermaria.objects.ativos().filter(
        data_atendimento__range=(date_start, date_end)
    ).select_related('aluno', 'aluno__turma', 'registrado_por').order_by('-data_atendimento', '-horario', '-id')
    if is_professor:
        enf_qs = enf_qs.filter(aluno__turma__in=turmas_qs)
    if classroom_filter:
        c_clean_enf = classroom_filter.replace('Sala', '').replace('sala', '').strip()
        enf_qs = enf_qs.filter(
            Q(aluno__turma__nome__iexact=classroom_filter) |
            Q(aluno__turma__nome__iexact=c_clean_enf) |
            Q(aluno__turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )
    if student_id_filter and str(student_id_filter).isdigit():
        enf_qs = enf_qs.filter(aluno_id=int(student_id_filter))

    enf_total = enf_qs.count()
    enf_saidas_imediatas = enf_qs.filter(saida_imediata=True).count()
    enf_afastamentos = enf_qs.filter(retornara_dia_seguinte=False).count()
    enf_criancas_atendidas = enf_qs.values('aluno_id').distinct().count()

    enf_motivos_agg = list(
        enf_qs.values('motivo').annotate(total=Count('id')).order_by('-total', 'motivo')[:6]
    )
    enf_motivos_labels = [m['motivo'] or 'Outros' for m in enf_motivos_agg]
    enf_motivos_data = [m['total'] for m in enf_motivos_agg]

    enf_recentes = [
        {
            'id': at.id,
            'aluno_nome': at.aluno.nome if at.aluno else 'Não informado',
            'turma_nome': at.aluno.turma.nome if (at.aluno and at.aluno.turma) else 'Geral',
            'data_fmt': at.data_atendimento.strftime('%d/%m/%Y') if at.data_atendimento else '-',
            'horario_fmt': at.horario.strftime('%H:%M') if at.horario else '',
            'motivo': at.motivo,
            'cid': at.cid or '',
            'saida_imediata': at.saida_imediata,
            'afastamento': not at.retornara_dia_seguinte,
            'registrado_por': at.registrado_por_display or 'Enfermagem',
        }
        for at in enf_qs[:6]
    ]

    enfermaria_dashboard = {
        'total': enf_total,
        'saidas_imediatas': enf_saidas_imediatas,
        'afastamentos': enf_afastamentos,
        'criancas_atendidas': enf_criancas_atendidas,
        'recentes': enf_recentes,
    }

    # =========================================================================
    # 10. MÓDULO VI: INFORMAÇÕES DE CONTRATOS & EMPENHOS NO PAINEL GERAL
    # =========================================================================
    pode_ver_contratos = bool(
        request.user.is_authenticated and getattr(request.user, 'pode_acessar_gestao_contratual', False)
    )
    contratos_dashboard = None
    if pode_ver_contratos:
        from .contratos_views import build_contratos_dashboard_summary
        contratos_dashboard = build_contratos_dashboard_summary(today=today)

    context = {
        'is_professor': is_professor,
        'sem_turma_vinculada': sem_turma_vinculada,
        'top_orgao_alunos_list': top_orgao_alunos_list,
        'today': today.isoformat(),
        'date_start': date_start.isoformat(),
        'date_end': date_end.isoformat(),
        'date_start_formatted': date_start.strftime('%d/%m/%Y'),
        'date_end_formatted': date_end.strftime('%d/%m/%Y'),
        'classroom_filter': classroom_filter,
        'student_id_filter': int(student_id_filter) if student_id_filter else '',
        'preset': preset,
        'turmas': turmas_qs,
        'available_years': sorted_years,
        'current_year': current_year,
        'all_active_students': all_active_students_dropdown,
        'salas_cards_data': salas_cards_data,
        'turmas_equipe_json': json.dumps(turmas_equipe_data),
        'novas_matriculas': novas_matriculas_qs,
        'novas_matriculas_count': novas_matriculas_count,
        'desligamentos': desligamentos_qs,
        'desligamentos_count': desligamentos_count,
        'alunos_periodo_modal_list': alunos_periodo_modal_list,
        'radar_risco': radar_risco,
        'students_json': json.dumps(students_json_list),
        'ranking_faltas_json': json.dumps(ranking_faltas),
        'ranking_atrasos_json': json.dumps(ranking_atrasos),
        'ranking_atestados_json': json.dumps(ranking_atestados),
        'frequencia_anos_json': json.dumps(year_charts_data),
        'orgaos_ranking': orgaos_ranking,
        'orgaos_stats': orgaos_stats,
        'enfermaria_dashboard': enfermaria_dashboard,
        'contratos_dashboard': contratos_dashboard,
        'pode_ver_contratos': pode_ver_contratos,
        'metrics': {
            'total_alunos': total_alunos_ativos,
            'total_alunos_periodo': total_alunos_periodo_acumulado,
            'alunos_periodo_ativos': alunos_periodo_ativos_count,
            'alunos_periodo_novos': alunos_periodo_novos_count,
            'alunos_periodo_desligados': alunos_periodo_desligados_count,
            'assiduidade_rate': assiduidade_rate,
            'total_presencas': total_presencas,
            'total_faltas': total_faltas,
            'total_faltas_injust': total_faltas_injust,
            'total_justificadas': total_justificadas,
            'total_registros': total_registros,
            'caderno_faltas_count': caderno_faltas_count,
            'caderno_faltas_justificadas': caderno_faltas_justificadas,
            'caderno_faltas_injustificadas': caderno_faltas_injustificadas,
            'atestados_count': atestados_count,
            'atestados_ativos_hoje': atestados_ativos_periodo,
            'delays_count': delays_count,
            'delays_minutes': delays_minutes,
            'saidas_count': saidas_count,
            'saidas_retornos': saidas_retornos,
            'amamentacao_count': amamentacao_count,
            'amamentacao_avg': amamentacao_avg,
            'amamentacao_dias': amamentacao_dias_count,
            'extracao_count': extracao_count,
            'extracao_avg': extracao_avg,
            'extracao_dias': extracao_dias_count,
            'espaco_materno_count': espaco_materno_count,
            'espaco_materno_dias': espaco_materno_dias_count,
        },
        'amam_total': amam_total_periodo,
        'extr_total': extr_total_periodo,
        'espaco_materno_total': amam_total_periodo + extr_total_periodo,
        'cal_by_day_json': json.dumps(cal_by_day),
        'charts_json': json.dumps({
            'chart1': {'labels': chart1_labels, 'data': chart1_data},
            'chart2': {'labels': chart2_labels, 'presentes': chart2_presentes, 'faltas': chart2_faltas},
            'chart3': {'labels': chart3_labels, 'data': chart3_data},
            'chart4': {'labels': chart4_labels, 'data': chart4_data},
            'chart5': {'labels': chart5_labels, 'data': chart5_data},
            'chart7': {'labels': chart7_labels, 'just': chart7_just, 'unjust': chart7_unjust},
            'chart8': {'labels': chart8_labels, 'just': chart8_just, 'unjust': chart8_unjust},
            'chart9': {'labels': chart9_labels, 'data': chart9_data},
            'matriculados_6m': {'labels': matriculados_labels, 'data': matriculados_data},
            'frequencia_mes_a_mes': year_charts_data.get('2026', {}),
            'amam_diaria': {'labels': amam_labels, 'data': amam_values, 'extracao_data': extr_values, 'total': amam_total_periodo, 'extracao_total': extr_total_periodo},
            'orgaos_comparison': {
                'labels': chart_orgaos_labels,
                'alunos': chart_orgaos_alunos,
                'pais': chart_orgaos_pais,
                'colors': chart_orgaos_colors,
            },
            'orgaos_donut': {
                'labels': chart_orgaos_labels,
                'data': chart_orgaos_alunos,
                'colors': chart_orgaos_colors,
            },
            'orgaos_pais_donut': {
                'labels': chart_orgaos_labels,
                'data': chart_orgaos_pais,
                'colors': chart_orgaos_colors,
            },
            'enfermaria_motivos': {
                'labels': enf_motivos_labels,
                'data': enf_motivos_data,
            },
        }),
        'active_tab': 'home',
        'active_module': None,
    }
    return context


@login_required
def dashboard_view(request):
    """
    Dashboard Geral do SEAMI 100% Integrado com os Dados Reais do PostgreSQL e Supabase
    """
    context = build_dashboard_context(request)
    return render(request, 'core/dashboard.html', context)


def _limpar_justificativa_falta(texto):
    """
    Remove prefixos automáticos entre colchetes gerados na sincronização da chamada
    (ex: '[Falta Justificada - Matutino] Viagem' -> 'Viagem'), preservando somente a justificativa.
    """
    import re
    if not texto:
        return ''
    partes_raw = str(texto).split('|')
    partes_limpas = []
    for p in partes_raw:
        limpo = re.sub(r'^(?:\s*\[[^\]]+\]\s*[-:|–—]?\s*)+', '', p.strip()).strip()
        if limpo:
            partes_limpas.append(limpo)
    if not partes_limpas:
        return ''
    # Deduplica partes idênticas (ex: mesmo motivo salvo nos turnos Matutino e Vespertino)
    unicas = []
    vistos = set()
    for item in partes_limpas:
        chave = item.lower()
        if chave not in vistos:
            vistos.add(chave)
            unicas.append(item)
    return ' | '.join(unicas)


def _normalizar_texto_rel(texto):
    """Remove acentos e normaliza para minúsculas para buscas e classificações de relatório."""
    import unicodedata
    if not texto:
        return ''
    nfkd = unicodedata.normalize('NFKD', str(texto))
    return ''.join(c for c in nfkd if not unicodedata.combining(c)).lower().strip()


def _is_orgao_ministerio_saude(orgao):
    """Retorna True se o órgão for o Órgão Central (Ministério da Saúde / MS)."""
    if not orgao:
        return False
    if getattr(orgao, 'is_central', False):
        return True
    sigla_norm = _normalizar_texto_rel(getattr(orgao, 'sigla', ''))
    nome_norm = _normalizar_texto_rel(getattr(orgao, 'nome', ''))
    if sigla_norm in ('ms', 'min. saude', 'minsaude'):
        return True
    if 'ministerio da saude' in nome_norm:
        return True
    return False


_REGRAS_DOENCAS_RELATORIO = [
    # (nome_padrao, contagiosa, categoria_risco, cid_prefixos, palavras_chave)
    ('Síndrome Mão-Pé-Boca', True, 'Alto Risco (Surto)', ['B08.4', 'B084'], ['mao pe boca', 'mao-pe-boca', 'coxsackie']),
    ('Conjuntivite', True, 'Alto Risco (Surto)', ['H10'], ['conjuntivite']),
    ('Varicela (Catapora)', True, 'Alto Risco (Surto)', ['B01'], ['varicela', 'catapora']),
    ('Gastroenterite / Virose Intestinal / Diarreia', True, 'Alto Risco (Surto)', ['A08', 'A09', 'K52'], ['gastroenterite', 'diarreia', 'rotavirus', 'virose intestinal', 'vomito e diarreia', 'infeccao intestinal']),
    ('COVID-19', True, 'Alto Risco (Surto)', ['U07', 'B34.2', 'B342'], ['covid', 'sars-cov', 'coronavirus']),
    ('Bronquiolite / VSR', True, 'Alto Risco (Surto)', ['J21'], ['bronquiolite', 'vsr', 'sincicial']),
    ('Influenza / Gripe / Síndrome Gripal / IVAS', True, 'Moderado (Respiratória)', ['J00', 'J06', 'J09', 'J10', 'J11'], ['influenza', 'gripe', 'sindrome gripal', 'ivas', 'resfriado', 'rinofaringite', 'coriza', 'estado gripal']),
    ('Pneumonia', True, 'Moderado (Respiratória)', ['J12', 'J13', 'J14', 'J15', 'J16', 'J17', 'J18'], ['pneumonia']),
    ('Amigdalite / Faringite / Estreptococose', True, 'Moderado (Respiratória)', ['J02', 'J03'], ['amigdalite', 'faringite', 'dor de garganta', 'garganta inflamada', 'estreptococo']),
    ('Escarlatina', True, 'Alto Risco (Surto)', ['A38'], ['escarlatina']),
    ('Impetigo / Infecção Cutânea Contagiosa', True, 'Alto Risco (Surto)', ['L01'], ['impetigo']),
    ('Escabiose (Sarna)', True, 'Alto Risco (Surto)', ['B86'], ['escabiose', 'sarna']),
    ('Pediculose (Piolho)', True, 'Alto Risco (Surto)', ['B85'], ['pediculose', 'piolho', 'lendea']),
    ('Caxumba (Parotidite)', True, 'Alto Risco (Surto)', ['B26'], ['caxumba', 'parotidite']),
    ('Sarampo / Rubéola / Exantema Viral', True, 'Alto Risco (Surto)', ['B05', 'B06', 'B08', 'B09'], ['sarampo', 'rubeola', 'roseola', 'exantema']),
    ('Meningite', True, 'Alto Risco (Notificação)', ['G00', 'G01', 'G02', 'G03', 'A39'], ['meningite']),
    ('Estomatite / Herpes', True, 'Moderado (Contato)', ['B00', 'K12'], ['estomatite', 'herpes', 'afta']),
    ('Dengue / Arbovirose', True, 'Monitoramento (Vetor)', ['A90', 'A91', 'A92'], ['dengue', 'chikungunya', 'zika']),
    ('Virose (Inespecífica)', True, 'Moderado (Viral)', ['B34'], ['virose', 'infeccao viral', 'viral']),
    # Não contagiosas / clínicas gerais
    ('Otite (Infecção de Ouvido)', False, 'Não Contagiosa', ['H65', 'H66'], ['otite', 'dor de ouvido']),
    ('Asma / Bronquite / Alergia / Rinite / Sinusite', False, 'Não Contagiosa', ['J01', 'J20', 'J30', 'J45', 'L50'], ['asma', 'bronquite', 'rinite', 'sinusite', 'alergia', 'urticaria', 'crise alergica', 'tosse alergica']),
    ('Febre (Sem Diagnóstico Específico)', False, 'Em Observação', ['R50'], ['febre', 'febril', 'pico febril']),
    ('Vômito / Dor Abdominal / Mal-Estar', False, 'Em Observação', ['R10', 'R11'], ['vomito', 'dor abdominal', 'dor de barriga', 'nausea', 'mal estar', 'mal-estar']),
    ('Trauma / Queda / Escoriação', False, 'Não Contagiosa', ['S00', 'S01', 'S09', 'T14'], ['queda', 'trauma', 'batida', 'escoriacao', 'machucado', 'fratura']),
    ('Consulta / Exame / Vacinação / Acompanhamento', False, 'Rotina / Preventivo', ['Z00', 'Z01', 'Z23', 'Z24', 'Z25', 'Z26', 'Z27', 'Z76'], ['consulta', 'pediatra', 'exame', 'vacina', 'dentista', 'retorno medico', 'acompanhamento', 'terapia', 'fono']),
]


def _classificar_doenca_relatorio(cid='', motivo='', observacao=''):
    """
    Normaliza CID + motivo + observação em um diagnóstico padronizado e indica se
    a condição possui potencial contagioso para monitoramento epidemiológico.
    """
    import re
    cid_clean = (cid or '').strip().upper()
    motivo_clean = (motivo or '').strip()
    obs_clean = (observacao or '').strip()

    # Tenta extrair um CID-10 do texto se o campo cid estiver vazio (ex: "J06.9", "H10", "A09")
    if not cid_clean:
        m_cid = re.search(r'\b([A-Z]\d{2}(?:\.\d{1,2})?)\b', f"{motivo_clean} {obs_clean}".upper())
        if m_cid:
            cid_clean = m_cid.group(1)

    texto_norm = _normalizar_texto_rel(f"{motivo_clean} {obs_clean}")

    # 1. Match por CID-10
    if cid_clean:
        cid_nodot = cid_clean.replace('.', '')
        for nome, contagiosa, categoria, cid_prefs, _ in _REGRAS_DOENCAS_RELATORIO:
            for pref in cid_prefs:
                pref_u = pref.upper()
                if cid_clean.startswith(pref_u) or cid_nodot.startswith(pref_u.replace('.', '')):
                    return {
                        'doenca': nome,
                        'contagiosa': contagiosa,
                        'categoria_risco': categoria,
                        'cid_detectado': cid_clean,
                    }

    # 2. Match por palavras-chave
    if texto_norm:
        for nome, contagiosa, categoria, _, keywords in _REGRAS_DOENCAS_RELATORIO:
            for kw in keywords:
                if kw in texto_norm:
                    return {
                        'doenca': nome,
                        'contagiosa': contagiosa,
                        'categoria_risco': categoria,
                        'cid_detectado': cid_clean,
                    }

    # 3. Fallback: usa CID ou motivo informado
    if cid_clean:
        resumo = motivo_clean[:42] if motivo_clean else 'Diagnóstico CID'
        return {
            'doenca': f"CID {cid_clean} — {resumo}",
            'contagiosa': False,
            'categoria_risco': 'CID Específico',
            'cid_detectado': cid_clean,
        }
    if motivo_clean:
        nome_custom = motivo_clean[:55]
        return {
            'doenca': nome_custom,
            'contagiosa': False,
            'categoria_risco': 'Outro Motivo',
            'cid_detectado': '',
        }
    if obs_clean:
        return {
            'doenca': obs_clean[:55],
            'contagiosa': False,
            'categoria_risco': 'Outro Motivo',
            'cid_detectado': '',
        }
    return {
        'doenca': 'Sem Diagnóstico / Motivo Não Informado',
        'contagiosa': False,
        'categoria_risco': 'Sem Informação',
        'cid_detectado': '',
    }


def build_relatorios_context(request):
    """
    Constrói o dicionário de contexto completo da Página de Relatórios do Caderno SEAMI.
    """
    today = timezone.localdate()
    current_year = today.year
    year_start = date(current_year, 1, 1)
    year_end = date(current_year, 12, 31)

    # Período padrão: Este Mês (idêntico ao Dashboard da página inicial)
    num_days_this_month = calendar.monthrange(today.year, today.month)[1]
    this_month_start = date(today.year, today.month, 1)
    this_month_end = date(today.year, today.month, num_days_this_month)

    valid_tabs = ['faltas', 'atrasos', 'frequencia', 'matriculas', 'doencas', 'permanencia', 'responsaveis_nao_ms']
    active_tab = request.GET.get('subtab', request.GET.get('tab', 'faltas')).strip()
    if active_tab == 'relatorios' or active_tab not in valid_tabs:
        active_tab = request.GET.get('subtab', request.GET.get('tab_relatorio', 'faltas')).strip()
        if active_tab not in valid_tabs:
            active_tab = 'faltas'

    date_start_str = request.GET.get('date_start')
    date_end_str = request.GET.get('date_end')
    classroom_filter = request.GET.get('classroom', '').strip()
    student_id_filter = request.GET.get('student_id', '').strip()
    justified_filter = request.GET.get('justified', 'all').strip()
    orgao_filter_rel = request.GET.get('orgao_id', '').strip()
    apenas_contagiosas_filter = request.GET.get('contagiosas', 'all').strip().lower()
    origem_doenca_filter = request.GET.get('origem_doenca', 'todas').strip().lower()
    if apenas_contagiosas_filter not in ['all', 'sim']:
        apenas_contagiosas_filter = 'all'
    if origem_doenca_filter not in ['todas', 'caderno', 'enfermaria']:
        origem_doenca_filter = 'todas'
    status_aluno_filter = request.GET.get('status_aluno', request.GET.get('status', 'all')).strip().lower()
    if status_aluno_filter not in ['ativos', 'inativos', 'ativo', 'inativo', 'all']:
        status_aluno_filter = 'all'
    if status_aluno_filter in ['ativo', 'ativos']:
        status_aluno_filter = 'ativos'
    elif status_aluno_filter in ['inativo', 'inativos']:
        status_aluno_filter = 'inativos'

    if not date_start_str or not date_end_str:
        # Padrão: sempre o mês atual de referência
        date_start = this_month_start
        date_end = this_month_end
    else:
        try:
            date_start = datetime.strptime(date_start_str, '%Y-%m-%d').date()
            date_end = datetime.strptime(date_end_str, '%Y-%m-%d').date()
            if date_start > date_end:
                date_start, date_end = date_end, date_start
        except ValueError:
            date_start = this_month_start
            date_end = this_month_end

    # Sincroniza alunos cujo desligamento já ocorreu para ativo=False (idêntico ao Painel Geral)
    Aluno.objects.filter(ativo=True, data_desligamento__lte=today).update(ativo=False)

    turmas_qs = Turma.objects.filter(ativo=True).order_by('nome')
    all_students_qs = Aluno.objects.all().select_related('turma').order_by('nome')
    if status_aluno_filter == 'ativos':
        all_students_qs = all_students_qs.filter(ativo=True)
    elif status_aluno_filter == 'inativos':
        all_students_qs = all_students_qs.filter(ativo=False)

    # Paleta de Cores das Turmas
    cores_salas = {
        'amizade': {'bg': '#f5f3ff', 'color': '#7c3aed', 'border': '#ddd6fe', 'emoji': '🎨'},
        'união': {'bg': '#fffbeb', 'color': '#d97706', 'border': '#fde68a', 'emoji': '🤝'},
        'uniao': {'bg': '#fffbeb', 'color': '#d97706', 'border': '#fde68a', 'emoji': '🤝'},
        'felicidade': {'bg': '#fdf2f8', 'color': '#db2777', 'border': '#fbcfe8', 'emoji': '✨'},
        'carinho': {'bg': '#ecfdf5', 'color': '#059669', 'border': '#a7f3d0', 'emoji': '🧸'},
        'alegria': {'bg': '#eff6ff', 'color': '#2563eb', 'border': '#bfdbfe', 'emoji': '👶'},
    }

    # =========================================================================
    # CÁLCULOS GERAIS DO ANO DE 2026 POR ALUNO (FALTAS EM REGISTROPRESENCA)
    # =========================================================================
    faltas_ano_qs = RegistroPresenca.objects.filter(
        status__in=[StatusPresenca.AUSENTE, StatusPresenca.JUSTIFICADO],
        data__gte=year_start,
        data__lte=year_end
    )
    if status_aluno_filter == 'ativos':
        faltas_ano_qs = faltas_ano_qs.filter(aluno__ativo=True)
    elif status_aluno_filter == 'inativos':
        faltas_ano_qs = faltas_ano_qs.filter(aluno__ativo=False)

    faltas_ano_agg = (
        faltas_ano_qs.values('aluno_id', 'aluno__nome').annotate(total_ano=Count('id'))
    )
    mapa_faltas_ano = {item['aluno_id']: item['total_ano'] for item in faltas_ano_agg if item['aluno_id']}
    total_faltas_ano_geral = sum(mapa_faltas_ano.values())

    # Alunos que atingiram o limite de 10+ faltas no ano
    alunos_limite_10_list = [
        item['aluno__nome'] for item in faltas_ano_agg
        if item['total_ano'] >= 10 and item['aluno__nome']
    ]
    alunos_limite_10_count = len(alunos_limite_10_list)
    alunos_limite_10_nomes = ", ".join(alunos_limite_10_list)

    # Mapa de atrasos acumulados no ano por aluno (Caderno SEAMI)
    atrasos_ano_qs = OcorrenciaCaderno.objects.filter(
        tipo=TipoOcorrencia.ATRASO,
        data__gte=year_start,
        data__lte=year_end
    )
    if status_aluno_filter == 'ativos':
        atrasos_ano_qs = atrasos_ano_qs.filter(aluno__ativo=True)
    elif status_aluno_filter == 'inativos':
        atrasos_ano_qs = atrasos_ano_qs.filter(aluno__ativo=False)

    atrasos_ano_agg = (
        atrasos_ano_qs.values('aluno_id').annotate(total_ano=Count('id'))
    )
    mapa_atrasos_ano = {item['aluno_id']: item['total_ano'] for item in atrasos_ano_agg if item['aluno_id']}
    total_atrasos_ano_geral = sum(mapa_atrasos_ano.values())

    # =========================================================================
    # 1. ABA RELATÓRIO DE FALTAS (CHAMADA DIÁRIA / REGISTROPRESENCA + CADERNO)
    # =========================================================================
    # Mapeia ocorrências do Caderno para enriquecer com CID/Documento/Comprovante se houver
    # (inclui ocorrências de múltiplos dias onde data <= reg.data <= data_fim)
    ocorrencias_caderno_map = {}
    for oc in OcorrenciaCaderno.objects.filter(
        tipo__in=[TipoOcorrencia.FALTA, TipoOcorrencia.ATESTADO],
        data__lte=date_end
    ).filter(
        Q(data_fim__gte=date_start) |
        (Q(data_fim__isnull=True) & Q(data__gte=date_start))
    ).select_related('aluno'):
        if oc.aluno_id:
            d_cur = max(oc.data, date_start)
            d_end_oc = min(oc.data_fim or oc.data, date_end)
            while d_cur <= d_end_oc:
                ocorrencias_caderno_map[(oc.aluno_id, d_cur)] = oc
                d_cur += timedelta(days=1)

    registros_faltas_qs = RegistroPresenca.objects.filter(
        status__in=[StatusPresenca.AUSENTE, StatusPresenca.JUSTIFICADO],
        data__gte=date_start,
        data__lte=date_end
    ).select_related('aluno', 'turma', 'diario_classe', 'registrado_por')

    classroom_clean = classroom_filter.replace('Sala', '').replace('sala', '').strip()
    if classroom_filter:
        registros_faltas_qs = registros_faltas_qs.filter(
            Q(turma__nome__iexact=classroom_filter) |
            Q(turma__nome__iexact=classroom_clean) |
            Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )
    if student_id_filter and str(student_id_filter).isdigit():
        registros_faltas_qs = registros_faltas_qs.filter(aluno_id=int(student_id_filter))

    if status_aluno_filter == 'ativos':
        registros_faltas_qs = registros_faltas_qs.filter(aluno__ativo=True)
    elif status_aluno_filter == 'inativos':
        registros_faltas_qs = registros_faltas_qs.filter(aluno__ativo=False)

    if justified_filter == 'sim':
        registros_faltas_qs = registros_faltas_qs.filter(status=StatusPresenca.JUSTIFICADO)
    elif justified_filter == 'nao':
        registros_faltas_qs = registros_faltas_qs.filter(status=StatusPresenca.AUSENTE)

    registros_faltas_qs = registros_faltas_qs.order_by('-data', 'aluno__nome')

    faltas_tabela_list = []
    criancas_impactadas_faltas_set = set()
    total_faltas_periodo = 0
    total_justificadas_periodo = 0
    total_nao_justificadas_periodo = 0

    for reg in registros_faltas_qs:
        total_faltas_periodo += 1
        if reg.aluno_id:
            criancas_impactadas_faltas_set.add(reg.aluno_id)

        is_just = (reg.status == StatusPresenca.JUSTIFICADO)
        if is_just:
            total_justificadas_periodo += 1
        else:
            total_nao_justificadas_periodo += 1

        nome_sala = reg.turma.nome.lower().strip() if reg.turma else ''
        turma_style = cores_salas.get(nome_sala, {'bg': '#f1f5f9', 'color': '#475569', 'border': '#cbd5e1', 'emoji': '🏫'})
        faltas_aluno_ano = mapa_faltas_ano.get(reg.aluno_id, 0)

        tipo_display = 'Justificada' if is_just else 'Não Justificada'

        # Busca dados adicionais do Caderno SEAMI (CID / Comprovante) se houver
        oc_extra = ocorrencias_caderno_map.get((reg.aluno_id, reg.data))
        motivo_text = _limpar_justificativa_falta(reg.observacao) if reg.observacao else ''
        cid_val = ''
        doc_val = None
        if oc_extra:
            if not motivo_text and oc_extra.motivo:
                motivo_text = _limpar_justificativa_falta(oc_extra.motivo)
            if not motivo_text and oc_extra.observacao:
                motivo_text = _limpar_justificativa_falta(oc_extra.observacao)
            cid_val = oc_extra.cid or ''
            doc_val = oc_extra.documento

        is_aluno_ativo = reg.aluno.ativo if reg.aluno else True
        aluno_status_display = 'Ativo' if is_aluno_ativo else 'Inativo'

        faltas_tabela_list.append({
            'data': reg.data,
            'data_fim': None,
            'periodo_formatado': reg.data.strftime('%d/%m/%Y'),
            'aluno': reg.aluno,
            'aluno_nome': reg.aluno.nome if reg.aluno else 'Não informado',
            'is_aluno_ativo': is_aluno_ativo,
            'aluno_status_display': aluno_status_display,
            'turma': reg.turma,
            'turma_nome': reg.turma.nome if reg.turma else 'Geral',
            'turma_style': turma_style,
            'tipo_falta': tipo_display,
            'is_justificada': is_just,
            'cid': cid_val,
            'motivo': motivo_text,
            'responsavel': reg.aluno.nome_responsavel if reg.aluno and reg.aluno.nome_responsavel else 'Responsável familiar',
            'telefone_responsavel': reg.aluno.telefone_responsavel if reg.aluno else '',
            'faltas_no_ano': faltas_aluno_ano,
            'is_alerta_10': faltas_aluno_ano >= 10,
            'documento': doc_val,
            'comprovante': doc_val,
        })

    # =========================================================================
    # 2. ABA RELATÓRIO DE ATRASOS
    # =========================================================================
    ocorrencias_atrasos_qs = OcorrenciaCaderno.objects.filter(
        tipo=TipoOcorrencia.ATRASO,
        data__gte=date_start,
        data__lte=date_end
    ).select_related('aluno', 'turma').order_by('-data', '-horario')

    if classroom_filter:
        ocorrencias_atrasos_qs = ocorrencias_atrasos_qs.filter(
            Q(turma__nome__iexact=classroom_filter) |
            Q(turma__nome__iexact=classroom_clean) |
            Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )
    if student_id_filter and student_id_filter.isdigit():
        ocorrencias_atrasos_qs = ocorrencias_atrasos_qs.filter(aluno_id=int(student_id_filter))

    if status_aluno_filter == 'ativos':
        ocorrencias_atrasos_qs = ocorrencias_atrasos_qs.filter(aluno__ativo=True)
    elif status_aluno_filter == 'inativos':
        ocorrencias_atrasos_qs = ocorrencias_atrasos_qs.filter(aluno__ativo=False)

    if justified_filter == 'sim':
        ocorrencias_atrasos_qs = ocorrencias_atrasos_qs.filter(justificado=True)
    elif justified_filter == 'nao':
        ocorrencias_atrasos_qs = ocorrencias_atrasos_qs.filter(justificado=False)

    # Agrupamento por Criança para a Tabela e Modal de Ocorrências (1 registro por criança)
    atrasos_por_aluno = {}
    criancas_impactadas_atrasos_set = set()
    total_atrasos_periodo = 0
    total_justificados_atrasos_periodo = 0
    total_nao_justificados_atrasos_periodo = 0

    for oc in ocorrencias_atrasos_qs:
        total_atrasos_periodo += 1
        if oc.justificado:
            total_justificados_atrasos_periodo += 1
        else:
            total_nao_justificados_atrasos_periodo += 1

        aid = oc.aluno_id or f"sem_aluno_{oc.id}"
        criancas_impactadas_atrasos_set.add(aid)

        if aid not in atrasos_por_aluno:
            nome_sala = oc.turma.nome.lower().strip() if oc.turma else (oc.aluno.turma.nome.lower().strip() if oc.aluno and oc.aluno.turma else '')
            turma_style = cores_salas.get(nome_sala, {'bg': '#f1f5f9', 'color': '#475569', 'border': '#cbd5e1', 'emoji': '🏫'})
            is_aluno_ativo = oc.aluno.ativo if oc.aluno else True
            aluno_status_display = 'Ativo' if is_aluno_ativo else 'Inativo'
            atrasos_aluno_ano = mapa_atrasos_ano.get(oc.aluno_id, 0)

            atrasos_por_aluno[aid] = {
                'aluno_id': oc.aluno_id or 0,
                'aluno': oc.aluno,
                'aluno_nome': oc.aluno.nome if oc.aluno else 'Não informado',
                'is_aluno_ativo': is_aluno_ativo,
                'aluno_status_display': aluno_status_display,
                'turma': oc.turma or (oc.aluno.turma if oc.aluno else None),
                'turma_nome': oc.turma.nome if oc.turma else (oc.aluno.turma.nome if oc.aluno and oc.aluno.turma else 'Geral'),
                'turma_style': turma_style,
                'responsavel': oc.aluno.nome_responsavel if (oc.aluno and oc.aluno.nome_responsavel) else 'Responsável familiar',
                'telefone_responsavel': oc.aluno.telefone_responsavel if oc.aluno else '',
                'atrasos_registrados': 0,
                'justificados_periodo': 0,
                'nao_justificados_periodo': 0,
                'atrasos_no_ano': atrasos_aluno_ano,
                'ocorrencias': []
            }

        item = atrasos_por_aluno[aid]
        item['atrasos_registrados'] += 1
        if oc.justificado:
            item['justificados_periodo'] += 1
        else:
            item['nao_justificados_periodo'] += 1

        item['ocorrencias'].append({
            'id': oc.id,
            'data': oc.data.strftime('%d/%m/%Y'),
            'data_raw': oc.data.strftime('%Y-%m-%d'),
            'horario': oc.horario.strftime('%H:%M') if oc.horario else '08:00',
            'tipo_atraso': 'Justificado' if oc.justificado else 'Não Justificado',
            'is_justificado': oc.justificado,
            'motivo': oc.motivo.strip() if (oc.motivo and oc.motivo.strip()) else 'Sem justificativa declarada',
            'documento_url': oc.documento.url if oc.documento else None,
            'responsavel': oc.aluno.nome_responsavel if (oc.aluno and oc.aluno.nome_responsavel) else 'Responsável familiar',
        })

    # Base completa de alunos para atender filtros como "zero_atrasos", "sem_nao_justificados" e "todos_alunos"
    alunos_base_atraso_qs = Aluno.objects.all().select_related('turma')
    if classroom_filter:
        alunos_base_atraso_qs = alunos_base_atraso_qs.filter(
            Q(turma__nome__iexact=classroom_filter) |
            Q(turma__nome__iexact=classroom_clean) |
            Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )
    if student_id_filter and student_id_filter.isdigit():
        alunos_base_atraso_qs = alunos_base_atraso_qs.filter(id=int(student_id_filter))
    if status_aluno_filter == 'ativos':
        alunos_base_atraso_qs = alunos_base_atraso_qs.filter(ativo=True)
    elif status_aluno_filter == 'inativos':
        alunos_base_atraso_qs = alunos_base_atraso_qs.filter(ativo=False)

    # Inclui alunos da base que tiveram 0 atrasos no período
    for al in alunos_base_atraso_qs:
        if al.id not in atrasos_por_aluno:
            nome_sala = al.turma.nome.lower().strip() if al.turma else ''
            turma_style = cores_salas.get(nome_sala, {'bg': '#f1f5f9', 'color': '#475569', 'border': '#cbd5e1', 'emoji': '🏫'})
            is_aluno_ativo = al.ativo
            aluno_status_display = 'Ativo' if is_aluno_ativo else 'Inativo'
            atrasos_aluno_ano = mapa_atrasos_ano.get(al.id, 0)

            atrasos_por_aluno[al.id] = {
                'aluno_id': al.id,
                'aluno': al,
                'aluno_nome': al.nome,
                'is_aluno_ativo': is_aluno_ativo,
                'aluno_status_display': aluno_status_display,
                'turma': al.turma,
                'turma_nome': al.turma.nome if al.turma else 'Geral',
                'turma_style': turma_style,
                'responsavel': al.nome_responsavel if al.nome_responsavel else 'Responsável familiar',
                'telefone_responsavel': al.telefone_responsavel or '',
                'atrasos_registrados': 0,
                'justificados_periodo': 0,
                'nao_justificados_periodo': 0,
                'atrasos_no_ano': atrasos_aluno_ano,
                'ocorrencias': []
            }

    # Classificação semântica de perfis e cálculo de contadores rápidos
    perfil_atraso_filter = request.GET.get('perfil_atraso', 'todos_atrasos')

    count_todos_atraso = 0
    count_zero_atrasos = 0
    count_sem_nao_justificados = 0
    count_mais_1_injustificado = 0
    count_sem_justificados = 0
    count_todos_alunos = len(atrasos_por_aluno)

    for item in atrasos_por_aluno.values():
        tot = item['atrasos_registrados']
        just = item['justificados_periodo']
        injust = item['nao_justificados_periodo']

        if tot > 0:
            count_todos_atraso += 1

        if tot == 0:
            count_zero_atrasos += 1
            count_sem_nao_justificados += 1
            item['perfil_atraso'] = 'zero_atrasos'
            item['perfil_label'] = '100% Pontual (0 atrasos)'
            item['perfil_badge'] = {'bg': '#ecfdf5', 'color': '#047857', 'border': '#a7f3d0'}
        elif injust == 0:
            count_sem_nao_justificados += 1
            item['perfil_atraso'] = 'apenas_justificados'
            item['perfil_label'] = 'Apenas Justificados'
            item['perfil_badge'] = {'bg': '#f0fdf4', 'color': '#16a34a', 'border': '#bbf7d0'}
        elif injust > 1 and just == 0:
            count_mais_1_injustificado += 1
            count_sem_justificados += 1
            item['perfil_atraso'] = 'critico'
            item['perfil_label'] = f'Crítico ({injust} s/ just.)'
            item['perfil_badge'] = {'bg': '#fef2f2', 'color': '#991b1b', 'border': '#fecaca'}
        elif injust > 1:
            count_mais_1_injustificado += 1
            item['perfil_atraso'] = 'mais_1_injustificado'
            item['perfil_label'] = f'Reincidente ({injust} injust.)'
            item['perfil_badge'] = {'bg': '#fff1f2', 'color': '#e11d48', 'border': '#fecdd3'}
        elif just == 0:
            count_sem_justificados += 1
            item['perfil_atraso'] = 'sem_justificados'
            item['perfil_label'] = '100% Injustificado'
            item['perfil_badge'] = {'bg': '#fffbeb', 'color': '#b45309', 'border': '#fde68a'}
        else:
            item['perfil_atraso'] = 'regular'
            item['perfil_label'] = 'Atraso Misto'
            item['perfil_badge'] = {'bg': '#f8fafc', 'color': '#475569', 'border': '#cbd5e1'}

    todos_alunos_list = list(atrasos_por_aluno.values())

    # Aplicação do filtro de perfil solicitado
    if perfil_atraso_filter == 'sem_nao_justificados':
        # Quem tem NENHUM registro de atraso não justificado (inclui pontuais e quem só teve justificados)
        atrasos_tabela_list = [a for a in todos_alunos_list if a['nao_justificados_periodo'] == 0]
        atrasos_tabela_list.sort(key=lambda x: (x['atrasos_registrados'], x['aluno_nome']))
    elif perfil_atraso_filter == 'zero_atrasos':
        # Quem NÃO TEM NENHUM registro de atraso (100% pontual)
        atrasos_tabela_list = [a for a in todos_alunos_list if a['atrasos_registrados'] == 0]
        atrasos_tabela_list.sort(key=lambda x: x['aluno_nome'])
    elif perfil_atraso_filter == 'mais_1_injustificado':
        # Quem tem mais de 1 atraso não justificado
        atrasos_tabela_list = [a for a in todos_alunos_list if a['nao_justificados_periodo'] > 1]
        atrasos_tabela_list.sort(key=lambda x: (x['nao_justificados_periodo'], x['atrasos_registrados']), reverse=True)
    elif perfil_atraso_filter == 'sem_justificados':
        # Quem tem atrasos, mas NENHUM justificado
        atrasos_tabela_list = [a for a in todos_alunos_list if a['justificados_periodo'] == 0 and a['atrasos_registrados'] > 0]
        atrasos_tabela_list.sort(key=lambda x: x['atrasos_registrados'], reverse=True)
    elif perfil_atraso_filter == 'todos_alunos':
        atrasos_tabela_list = list(todos_alunos_list)
        atrasos_tabela_list.sort(key=lambda x: (x['atrasos_registrados'], x['aluno_nome']), reverse=True)
    else: # 'todos_atrasos' (padrão)
        atrasos_tabela_list = [a for a in todos_alunos_list if a['atrasos_registrados'] > 0]
        atrasos_tabela_list.sort(key=lambda x: x['atrasos_registrados'], reverse=True)


    # =========================================================================
    # 3. ABA FREQUÊNCIA VS MATRICULADOS & DADOS HISTÓRICOS UNIFICADOS
    # =========================================================================
    from presencas.services import get_historical_frequency_data, calcular_consolidado_mensal_sistema
    historical_raw_data = get_historical_frequency_data()

    # Formata a lista histórica legada (2019 até Julho de 2026)
    historical_formatted_list = []
    historical_by_year_map = {}
    available_years_set = set()

    for h in historical_raw_data:
        m_str = h.get('month', '')
        if not m_str or '-' not in m_str:
            continue
        try:
            y_val, m_val = int(m_str.split('-')[0]), int(m_str.split('-')[1])
            # Se for Agosto/2026 em diante, será gerado em tempo real pelo sistema
            if y_val == 2026 and m_val >= 8:
                continue

            available_years_set.add(y_val)
            enrolled = int(h.get('enrolled', 0))
            present = int(h.get('present', 0))
            absences = max(enrolled - present, 0)
            pct = round((present / enrolled) * 100) if enrolled > 0 else 0
            m_ext = MONTH_NAMES_PT[m_val] if (0 <= m_val < len(MONTH_NAMES_PT)) else str(m_val)
            m_formatted = f"{m_ext} / {y_val}"

            item = {
                'id': h.get('id', m_str),
                'month': m_str,
                'month_formatted': m_formatted,
                'year': y_val,
                'month_num': m_val,
                'enrolled': enrolled,
                'present': present,
                'absences': absences,
                'percentage': pct,
                'origem': 'historico',
                'origem_label': 'Histórico',
                'dias_letivos': '-',
            }
            historical_formatted_list.append(item)
            if y_val not in historical_by_year_map:
                historical_by_year_map[y_val] = []
            historical_by_year_map[y_val].append(item)
        except Exception:
            continue

    # Calcula e injeta os meses operacionais do sistema (Agosto/2026 até hoje) com a MÁXIMA de matriculados
    meses_sistema, consolidado_sistema = calcular_consolidado_mensal_sistema(
        ano_inicio=2026,
        mes_inicio=8,
        turma_id=classroom_filter or None,
        status_aluno=status_aluno_filter
    )

    for ms in meses_sistema:
        historical_formatted_list.append(ms)
        available_years_set.add(ms['year'])
        if ms['year'] not in historical_by_year_map:
            historical_by_year_map[ms['year']] = []
        historical_by_year_map[ms['year']].append(ms)

    # Ordena a tabela histórica unificada decrescente (mais recente no topo)
    historical_formatted_list.sort(key=lambda x: (x['year'], x['month_num']), reverse=True)
    available_years = sorted(list(available_years_set), reverse=True)

    # Considera estritamente dias úteis (Segunda a Sexta), ignorando ausências futuras sem diário lançado
    registros_periodo_all = RegistroPresenca.objects.filter(
        data__gte=date_start,
        data__lte=date_end,
        data__week_day__in=[2, 3, 4, 5, 6]
    ).filter(
        Q(data__lte=today) | Q(diario_classe__isnull=False) | Q(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL])
    ).select_related('turma', 'aluno')

    if classroom_filter:
        c_clean = classroom_filter.replace('Sala', '').replace('sala', '').strip()
        registros_periodo_all = registros_periodo_all.filter(
            Q(turma__nome__iexact=classroom_filter) |
            Q(turma__nome__iexact=c_clean) |
            Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )

    if status_aluno_filter == 'ativos':
        registros_periodo_all = registros_periodo_all.filter(aluno__ativo=True)
    elif status_aluno_filter == 'inativos':
        registros_periodo_all = registros_periodo_all.filter(aluno__ativo=False)

    datas_chamada_efetiva = set(
        d for d in registros_periodo_all.filter(
            Q(diario_classe__isnull=False) | Q(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL])
        ).values_list('data', flat=True)
        if d.weekday() < 5
    )
    datas_chamada_distintas = datas_chamada_efetiva or set(
        d for d in registros_periodo_all.values_list('data', flat=True) if d.weekday() < 5
    )
    if datas_chamada_efetiva:
        registros_periodo_all = registros_periodo_all.filter(data__in=datas_chamada_efetiva)
    dias_com_chamada_count = len(datas_chamada_distintas) or 1

    aluno_mat_base = Aluno.objects.all()
    if classroom_filter:
        c_clean = classroom_filter.replace('Sala', '').replace('sala', '').strip()
        aluno_mat_base = aluno_mat_base.filter(
            Q(turma__nome__iexact=classroom_filter) |
            Q(turma__nome__iexact=c_clean) |
            Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )
    if status_aluno_filter == 'ativos':
        aluno_mat_base = aluno_mat_base.filter(ativo=True)
    elif status_aluno_filter == 'inativos':
        aluno_mat_base = aluno_mat_base.filter(ativo=False)

    # MÁXIMA de alunos matriculados ativos no período selecionado (Pico simultâneo de matrículas)
    # Somente considera crianças cuja data_entrada <= d_pico e d_pico <= today (exclui entradas previstas futuras)
    effective_date_end_rel = min(date_end, today)
    max_matriculados_periodo = 0
    if date_start <= today:
        dias_chamada_validos = [d for d in sorted(list(datas_chamada_distintas)) if d <= effective_date_end_rel]
        dias_para_pico = dias_chamada_validos if dias_chamada_validos else [date_start, effective_date_end_rel]
        for d_pico in dias_para_pico:
            c_pico = aluno_mat_base.filter(
                Q(data_entrada__isnull=True) | Q(data_entrada__lte=d_pico)
            ).filter(
                Q(data_desligamento__isnull=True) | Q(data_desligamento__gte=d_pico)
            ).count()
            c_chamada_pico = registros_periodo_all.filter(
                data=d_pico,
                status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL, StatusPresenca.AUSENTE, StatusPresenca.JUSTIFICADO]
            ).filter(
                Q(aluno__data_entrada__isnull=True) | Q(aluno__data_entrada__lte=d_pico)
            ).count()
            pico_efetivo = max(c_pico, c_chamada_pico)
            if pico_efetivo > max_matriculados_periodo:
                max_matriculados_periodo = pico_efetivo

        if max_matriculados_periodo == 0:
            max_matriculados_periodo = aluno_mat_base.filter(
                Q(data_entrada__isnull=True) | Q(data_entrada__lte=effective_date_end_rel)
            ).filter(
                Q(data_desligamento__isnull=True) | Q(data_desligamento__gte=date_start)
            ).count()

    total_matriculados_ativos = max_matriculados_periodo

    total_pres_p = registros_periodo_all.filter(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL]).count()
    total_falt_p = registros_periodo_all.filter(status__in=[StatusPresenca.AUSENTE, StatusPresenca.JUSTIFICADO]).count()
    total_reg_p = total_pres_p + total_falt_p

    media_presentes_dia = round(total_pres_p / max(dias_com_chamada_count, 1)) if dias_com_chamada_count > 0 else 0
    frequencia_media_taxa = round((total_pres_p / total_reg_p) * 100) if total_reg_p > 0 else 100

    # Monta os dados para o gráfico consolidado mês a mês do ano atual (2026) combinando histórico + tempo real
    MONTH_ABBREV_LIST = ['', 'Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun', 'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez']
    import calendar as _cal
    from django.utils import timezone as _tz
    _mes_atual_sistema = _tz.localdate().month if current_year == _tz.localdate().year else 12
    max_mes_grafico = max(_mes_atual_sistema, 8) if current_year == 2026 else 12

    freq_mes_labels = [MONTH_ABBREV_LIST[m] for m in range(1, max_mes_grafico + 1)]
    freq_mes_presentes = []
    freq_mes_ausentes = []
    freq_mes_matriculados = []

    for m_i in range(1, max_mes_grafico + 1):
        m_k = f"{current_year}-{m_i:02d}"
        h_found = next((h for h in historical_formatted_list if h['month'] == m_k), None)
        if h_found and (h_found.get('origem') == 'sistema' or (status_aluno_filter == 'all' and not classroom_filter)):
            freq_mes_presentes.append(h_found['present'])
            freq_mes_ausentes.append(h_found['absences'])
            freq_mes_matriculados.append(h_found['enrolled'])
        else:
            _last_day = _cal.monthrange(current_year, m_i)[1]
            start_m_i = date(current_year, m_i, 1)
            end_m_i = date(current_year, m_i, _last_day)

            # Chamadas do mês estritamente em dias úteis (Segunda a Sexta)
            regs_mes = RegistroPresenca.objects.filter(
                data__year=current_year,
                data__month=m_i,
                data__week_day__in=[2, 3, 4, 5, 6]
            ).filter(
                Q(data__lte=today) | Q(diario_classe__isnull=False) | Q(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL])
            )
            if classroom_filter:
                c_clean = classroom_filter.replace('Sala', '').replace('sala', '').strip()
                regs_mes = regs_mes.filter(
                    Q(turma__nome__iexact=classroom_filter) |
                    Q(turma__nome__iexact=c_clean) |
                    Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
                )
            if status_aluno_filter == 'ativos':
                regs_mes = regs_mes.filter(aluno__ativo=True)
            elif status_aluno_filter == 'inativos':
                regs_mes = regs_mes.filter(aluno__ativo=False)

            datas_chamada_efetiva_m = set(
                regs_mes.filter(
                    Q(diario_classe__isnull=False) | Q(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL])
                ).values_list('data', flat=True)
            )
            datas_chamada_m = datas_chamada_efetiva_m or set(regs_mes.values_list('data', flat=True))
            dias_chamada_mes = len(datas_chamada_m)
            if datas_chamada_efetiva_m:
                regs_mes = regs_mes.filter(data__in=datas_chamada_efetiva_m)
            
            # MÁXIMA de matriculados no mês (Pico simultâneo de matrículas efetivadas até hoje)
            max_m_val = 0
            if start_m_i <= today:
                end_m_eff = min(end_m_i, today)
                dias_chamada_m_validos = [d for d in sorted(list(datas_chamada_m)) if d <= end_m_eff]
                dias_teste_m = dias_chamada_m_validos if dias_chamada_m_validos else [
                    date(current_year, m_i, _d) for _d in range(1, end_m_eff.day + 1)
                    if date(current_year, m_i, _d).weekday() < 5
                ]
                for _d_t in dias_teste_m:
                    _c_m = aluno_mat_base.filter(
                        Q(data_entrada__isnull=True) | Q(data_entrada__lte=_d_t)
                    ).filter(
                        Q(data_desligamento__isnull=True) | Q(data_desligamento__gte=_d_t)
                    ).count()
                    _c_chamada_m = regs_mes.filter(
                        data=_d_t,
                        status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL, StatusPresenca.AUSENTE, StatusPresenca.JUSTIFICADO]
                    ).filter(
                        Q(aluno__data_entrada__isnull=True) | Q(aluno__data_entrada__lte=_d_t)
                    ).count() if dias_chamada_mes > 0 else 0
                    _pico_m = max(_c_m, _c_chamada_m)
                    if _pico_m > max_m_val:
                        max_m_val = _pico_m

                if max_m_val == 0:
                    max_m_val = aluno_mat_base.filter(
                        Q(data_entrada__isnull=True) | Q(data_entrada__lte=end_m_eff)
                    ).filter(
                        Q(data_desligamento__isnull=True) | Q(data_desligamento__gte=start_m_i)
                    ).count()

            m_val = max_m_val

            p_val = 0
            if dias_chamada_mes > 0:
                pres_mes = regs_mes.filter(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL]).count()
                p_val = round(pres_mes / dias_chamada_mes)

            a_val = max(m_val - p_val, 0)

            freq_mes_presentes.append(p_val)
            freq_mes_ausentes.append(a_val)
            freq_mes_matriculados.append(m_val)

    # Tabela diária consolidada Geral (sem quebrar por sala, apenas dias úteis até hoje)
    freq_tabela_list = []
    for d in sorted(list(datas_chamada_distintas), reverse=True)[:30]:
        if d.weekday() >= 5 or d > today:
            continue
        regs_dt = registros_periodo_all.filter(data=d).filter(
            Q(aluno__data_entrada__isnull=True) | Q(aluno__data_entrada__lte=d)
        )
        if not regs_dt.exists():
            continue
        pres = regs_dt.filter(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL]).count()
        falt = regs_dt.filter(status__in=[StatusPresenca.AUSENTE, StatusPresenca.JUSTIFICADO]).count()
        tot = pres + falt
        taxa = round((pres / tot) * 100) if tot > 0 else 100
        mat_d_qs = aluno_mat_base.filter(
            Q(data_entrada__isnull=True) | Q(data_entrada__lte=d)
        ).filter(
            Q(data_desligamento__isnull=True) | Q(data_desligamento__gte=d)
        )
        mat_d = max(mat_d_qs.count(), tot)

        freq_tabela_list.append({
            'data': d,
            'matriculados': mat_d,
            'presentes': pres,
            'faltas': falt,
            'taxa': taxa,
        })

    # =========================================================================
    # 4. ABA MATRÍCULA / DESLIGAMENTOS
    # =========================================================================
    # Novas Matrículas no período do filtro
    novas_mat_qs = Aluno.objects.filter(
        data_entrada__range=(date_start, date_end)
    ).select_related('turma').order_by('-data_entrada')
    if classroom_filter:
        novas_mat_qs = novas_mat_qs.filter(turma__nome__iexact=classroom_filter)
    if status_aluno_filter == 'ativos':
        novas_mat_qs = novas_mat_qs.filter(ativo=True)
    elif status_aluno_filter == 'inativos':
        novas_mat_qs = novas_mat_qs.filter(ativo=False)

    # Desligamentos Realizados (data_desligamento <= today)
    deslig_realizados_qs = Aluno.objects.filter(
        data_desligamento__range=(date_start, date_end),
        data_desligamento__lte=today
    ).select_related('turma').order_by('-data_desligamento')
    if classroom_filter:
        deslig_realizados_qs = deslig_realizados_qs.filter(turma__nome__iexact=classroom_filter)
    if status_aluno_filter == 'ativos':
        deslig_realizados_qs = deslig_realizados_qs.filter(ativo=True)
    elif status_aluno_filter == 'inativos':
        deslig_realizados_qs = deslig_realizados_qs.filter(ativo=False)

    # Desligamentos Previstos no Ano Atual (data_desligamento > today)
    all_deslig_previstos_year_qs = Aluno.objects.filter(
        data_desligamento__year=current_year,
        data_desligamento__gt=today
    ).select_related('turma').order_by('data_desligamento')
    if classroom_filter:
        all_deslig_previstos_year_qs = all_deslig_previstos_year_qs.filter(turma__nome__iexact=classroom_filter)
    if status_aluno_filter == 'ativos':
        all_deslig_previstos_year_qs = all_deslig_previstos_year_qs.filter(ativo=True)
    elif status_aluno_filter == 'inativos':
        all_deslig_previstos_year_qs = all_deslig_previstos_year_qs.filter(ativo=False)

    # Desligamentos Previstos no período do filtro (se houver no range específico)
    deslig_previstos_qs = Aluno.objects.filter(
        data_desligamento__range=(date_start, date_end),
        data_desligamento__gt=today
    ).select_related('turma').order_by('data_desligamento')
    if classroom_filter:
        deslig_previstos_qs = deslig_previstos_qs.filter(turma__nome__iexact=classroom_filter)
    if status_aluno_filter == 'ativos':
        deslig_previstos_qs = deslig_previstos_qs.filter(ativo=True)
    elif status_aluno_filter == 'inativos':
        deslig_previstos_qs = deslig_previstos_qs.filter(ativo=False)

    # Gráfico de Evolução Mensal (Matrículas, Desligamentos Realizados, Desligamentos Previstos) - 12 Meses
    mat_evolucao_labels = ['Jan', 'Fev', 'Mar', 'Abr', 'Mai', 'Jun', 'Jul', 'Ago', 'Set', 'Out', 'Nov', 'Dez']
    mat_evolucao_entradas = [novas_mat_qs.filter(data_entrada__month=m).count() for m in range(1, 13)]
    mat_evolucao_saidas_real = [deslig_realizados_qs.filter(data_desligamento__month=m).count() for m in range(1, 13)]
    mat_evolucao_saidas_prev = [all_deslig_previstos_year_qs.filter(data_desligamento__month=m).count() for m in range(1, 13)]

    # Tabela Mês / Ano por Turma (Jan a Dez do Ano)
    mat_tabela_list = []
    for m_idx in range(12, 0, -1):
        m_label = f"{MONTH_NAMES_PT[m_idx]} / {current_year}"
        for t in turmas_qs:
            t_style = cores_salas.get(t.nome.lower().strip(), {'bg': '#f1f5f9', 'color': '#475569', 'border': '#cbd5e1', 'emoji': '🏫'})
            mat_t = t.alunos.ativos(today).count() if status_aluno_filter in ['all', 'ativos'] else t.alunos.filter(ativo=False).count()
            novas_t = novas_mat_qs.filter(turma=t, data_entrada__year=current_year, data_entrada__month=m_idx).count()
            desl_r_t = deslig_realizados_qs.filter(turma=t, data_desligamento__year=current_year, data_desligamento__month=m_idx).count()
            desl_p_t = all_deslig_previstos_year_qs.filter(turma=t, data_desligamento__year=current_year, data_desligamento__month=m_idx).count()

            mat_tabela_list.append({
                'mes_ano': m_label,
                'turma': t,
                'turma_style': t_style,
                'novas_matriculas': novas_t,
                'deslig_realizados': desl_r_t,
                'deslig_previstos': desl_p_t,
                'matriculados_ativos': mat_t,
            })

    # =========================================================================
    # 5. ABA RELATÓRIO DE FALTAS E ATESTADOS CONSOLIDADO POR DOENÇA (CONTÁGIO)
    # =========================================================================
    from collections import defaultdict
    import statistics

    doencas_registros_list = []
    chaves_caderno_doenca = set()

    # 5A. Ocorrências do Caderno SEAMI (Atestados Médicos e Faltas no período)
    if origem_doenca_filter in ['todas', 'caderno']:
        oc_doencas_qs = OcorrenciaCaderno.objects.filter(
            tipo__in=[TipoOcorrencia.ATESTADO, TipoOcorrencia.FALTA],
            data__lte=date_end
        ).filter(
            Q(data_fim__gte=date_start) |
            (Q(data_fim__isnull=True) & Q(data__gte=date_start))
        ).select_related('aluno', 'turma', 'aluno__turma').order_by('-data', 'aluno__nome')

        if classroom_filter:
            oc_doencas_qs = oc_doencas_qs.filter(
                Q(turma__nome__iexact=classroom_filter) |
                Q(turma__nome__iexact=classroom_clean) |
                Q(aluno__turma__nome__iexact=classroom_filter) |
                Q(aluno__turma__nome__iexact=classroom_clean) |
                Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
            )
        if student_id_filter and str(student_id_filter).isdigit():
            oc_doencas_qs = oc_doencas_qs.filter(aluno_id=int(student_id_filter))
        if status_aluno_filter == 'ativos':
            oc_doencas_qs = oc_doencas_qs.filter(aluno__ativo=True)
        elif status_aluno_filter == 'inativos':
            oc_doencas_qs = oc_doencas_qs.filter(aluno__ativo=False)

        for oc in oc_doencas_qs:
            d_ini = max(oc.data, date_start)
            d_fim = min(oc.data_fim or oc.data, date_end)
            dias_afast = max(1, (d_fim - d_ini).days + 1)

            if oc.aluno_id:
                dc = d_ini
                while dc <= d_fim:
                    chaves_caderno_doenca.add((oc.aluno_id, dc))
                    dc += timedelta(days=1)

            clf = _classificar_doenca_relatorio(oc.cid, oc.motivo, oc.observacao)
            if apenas_contagiosas_filter == 'sim' and not clf['contagiosa']:
                continue

            turma_obj = oc.turma or (oc.aluno.turma if oc.aluno else None)
            turma_nome = turma_obj.nome if turma_obj else 'Geral'
            turma_style = cores_salas.get(turma_nome.lower().strip(), {'bg': '#f1f5f9', 'color': '#475569', 'border': '#cbd5e1', 'emoji': '🏫'})
            origem_lbl = 'Atestado Médico' if oc.tipo == TipoOcorrencia.ATESTADO else ('Falta Justificada' if oc.justificado else 'Falta (Caderno)')
            periodo_fmt = (
                f"{oc.data.strftime('%d/%m/%Y')} a {oc.data_fim.strftime('%d/%m/%Y')}"
                if (oc.data_fim and oc.data_fim != oc.data)
                else oc.data.strftime('%d/%m/%Y')
            )

            doencas_registros_list.append({
                'data': oc.data,
                'data_iso': oc.data.isoformat(),
                'periodo_fmt': periodo_fmt,
                'dias': dias_afast,
                'aluno_id': oc.aluno_id or 0,
                'aluno_nome': oc.aluno.nome if oc.aluno else 'Não informado',
                'is_aluno_ativo': oc.aluno.ativo if oc.aluno else True,
                'turma_nome': turma_nome,
                'turma_style': turma_style,
                'origem': origem_lbl,
                'origem_tipo': 'atestado' if oc.tipo == TipoOcorrencia.ATESTADO else 'falta',
                'doenca': clf['doenca'],
                'contagiosa': clf['contagiosa'],
                'categoria_risco': clf['categoria_risco'],
                'cid': clf['cid_detectado'] or (oc.cid or ''),
                'motivo_original': (oc.motivo or oc.observacao or '').strip() or 'Não especificado',
                'documento_url': oc.documento.url if oc.documento else '',
            })

        # 5B. Faltas da Chamada Diária com observação clínica que não estão no Caderno
        for row_f in faltas_tabela_list:
            al_obj = row_f.get('aluno')
            al_id = al_obj.id if al_obj else None
            dt_f = row_f.get('data')
            if al_id and (al_id, dt_f) in chaves_caderno_doenca:
                continue
            mot_f = (row_f.get('motivo') or '').strip()
            cid_f = (row_f.get('cid') or '').strip()
            if not mot_f and not cid_f:
                continue
            clf = _classificar_doenca_relatorio(cid_f, mot_f, '')
            if apenas_contagiosas_filter == 'sim' and not clf['contagiosa']:
                continue
            turma_nome = row_f.get('turma_nome') or 'Geral'
            turma_style = row_f.get('turma_style') or {'bg': '#f1f5f9', 'color': '#475569', 'border': '#cbd5e1', 'emoji': '🏫'}
            doencas_registros_list.append({
                'data': dt_f,
                'data_iso': dt_f.isoformat() if dt_f else '',
                'periodo_fmt': dt_f.strftime('%d/%m/%Y') if dt_f else '-',
                'dias': 1,
                'aluno_id': al_id or 0,
                'aluno_nome': row_f.get('aluno_nome') or 'Não informado',
                'is_aluno_ativo': row_f.get('is_aluno_ativo', True),
                'turma_nome': turma_nome,
                'turma_style': turma_style,
                'origem': 'Chamada (Justificada)' if row_f.get('is_justificada') else 'Chamada (Falta)',
                'origem_tipo': 'falta',
                'doenca': clf['doenca'],
                'contagiosa': clf['contagiosa'],
                'categoria_risco': clf['categoria_risco'],
                'cid': clf['cid_detectado'] or cid_f,
                'motivo_original': mot_f or 'Não especificado',
                'documento_url': row_f['comprovante'].url if row_f.get('comprovante') else '',
            })

    # 5C. Atendimentos da Enfermaria no período (enriquece vigilância epidemiológica)
    if origem_doenca_filter in ['todas', 'enfermaria']:
        enf_doencas_qs = AtendimentoEnfermaria.objects.ativos().filter(
            data_atendimento__range=(date_start, date_end)
        ).select_related('aluno', 'aluno__turma').order_by('-data_atendimento', '-horario')

        if classroom_filter:
            enf_doencas_qs = enf_doencas_qs.filter(
                Q(aluno__turma__nome__iexact=classroom_filter) |
                Q(aluno__turma__nome__iexact=classroom_clean) |
                Q(aluno__turma_id=classroom_filter if classroom_filter.isdigit() else None)
            )
        if student_id_filter and str(student_id_filter).isdigit():
            enf_doencas_qs = enf_doencas_qs.filter(aluno_id=int(student_id_filter))
        if status_aluno_filter == 'ativos':
            enf_doencas_qs = enf_doencas_qs.filter(aluno__ativo=True)
        elif status_aluno_filter == 'inativos':
            enf_doencas_qs = enf_doencas_qs.filter(aluno__ativo=False)

        for at in enf_doencas_qs:
            mot_full = ' — '.join([x for x in [(at.motivo or '').strip(), (at.motivo_detalhado or '').strip()] if x])
            clf = _classificar_doenca_relatorio(at.cid, mot_full, at.observacoes_medicas)
            if apenas_contagiosas_filter == 'sim' and not clf['contagiosa']:
                continue
            turma_nome = at.aluno.turma.nome if (at.aluno and at.aluno.turma) else 'Geral'
            turma_style = cores_salas.get(turma_nome.lower().strip(), {'bg': '#f1f5f9', 'color': '#475569', 'border': '#cbd5e1', 'emoji': '🏫'})
            doencas_registros_list.append({
                'data': at.data_atendimento,
                'data_iso': at.data_atendimento.isoformat() if at.data_atendimento else '',
                'periodo_fmt': at.data_atendimento.strftime('%d/%m/%Y') if at.data_atendimento else '-',
                'dias': 1,
                'aluno_id': at.aluno_id or 0,
                'aluno_nome': at.aluno.nome if at.aluno else 'Não informado',
                'is_aluno_ativo': at.aluno.ativo if at.aluno else True,
                'turma_nome': turma_nome,
                'turma_style': turma_style,
                'origem': 'Enfermaria (Saída Imediata)' if at.saida_imediata else 'Enfermaria',
                'origem_tipo': 'enfermaria',
                'doenca': clf['doenca'],
                'contagiosa': clf['contagiosa'],
                'categoria_risco': clf['categoria_risco'],
                'cid': clf['cid_detectado'] or (at.cid or ''),
                'motivo_original': mot_full or (at.observacoes_medicas or '').strip() or 'Atendimento clínico',
                'documento_url': '',
            })

    doencas_registros_list.sort(key=lambda x: (x['data_iso'], x['aluno_nome']), reverse=True)

    # Consolidação agrupada por Doença + Detecção de Surtos/Clusters por Sala
    doencas_agg_map = {}
    for rec in doencas_registros_list:
        key_d = rec['doenca']
        if key_d not in doencas_agg_map:
            doencas_agg_map[key_d] = {
                'doenca': key_d,
                'contagiosa': rec['contagiosa'],
                'categoria_risco': rec['categoria_risco'],
                'cids_set': set(),
                'ocorrencias': 0,
                'atestados_count': 0,
                'faltas_count': 0,
                'enfermaria_count': 0,
                'dias_afastamento': 0,
                'alunos_set': set(),
                'salas_alunos': defaultdict(set),
                'ultima_data': rec['data'],
            }
        g = doencas_agg_map[key_d]
        g['ocorrencias'] += 1
        g['dias_afastamento'] += rec['dias']
        if rec['origem_tipo'] == 'atestado':
            g['atestados_count'] += 1
        elif rec['origem_tipo'] == 'enfermaria':
            g['enfermaria_count'] += 1
        else:
            g['faltas_count'] += 1
        if rec['cid']:
            g['cids_set'].add(rec['cid'])
        if rec['aluno_id']:
            g['alunos_set'].add(rec['aluno_id'])
            g['salas_alunos'][rec['turma_nome']].add(rec['aluno_id'])
        if rec['data'] and (not g['ultima_data'] or rec['data'] > g['ultima_data']):
            g['ultima_data'] = rec['data']

    doencas_consolidado_list = []
    doencas_alertas_surto = []
    salas_em_alerta_set = set()

    for g in doencas_agg_map.values():
        salas_resumo = []
        salas_cluster = []
        for sala_n, al_set in sorted(g['salas_alunos'].items(), key=lambda kv: (-len(kv[1]), kv[0])):
            qtd_s = len(al_set)
            salas_resumo.append(f"{sala_n} ({qtd_s})")
            if g['contagiosa'] and qtd_s >= 2:
                salas_cluster.append({'sala': sala_n, 'criancas': qtd_s})
                salas_em_alerta_set.add(sala_n)

        is_alerta_surto = bool(g['contagiosa'] and (len(salas_cluster) > 0 or len(g['alunos_set']) >= 3))
        if is_alerta_surto:
            doencas_alertas_surto.append({
                'doenca': g['doenca'],
                'categoria_risco': g['categoria_risco'],
                'total_criancas': len(g['alunos_set']),
                'total_ocorrencias': g['ocorrencias'],
                'salas_cluster': [f"Sala {sc['sala']} ({sc['criancas']} crianças)" for sc in salas_cluster] or [f"Sala {s}" for s in salas_resumo],
                'ultima_data': g['ultima_data'].strftime('%d/%m/%Y') if g['ultima_data'] else '-',
            })

        doencas_consolidado_list.append({
            'doenca': g['doenca'],
            'contagiosa': g['contagiosa'],
            'categoria_risco': g['categoria_risco'],
            'cids_str': ', '.join(sorted(g['cids_set'])) if g['cids_set'] else '-',
            'ocorrencias': g['ocorrencias'],
            'atestados_count': g['atestados_count'],
            'faltas_count': g['faltas_count'],
            'enfermaria_count': g['enfermaria_count'],
            'dias_afastamento': g['dias_afastamento'],
            'criancas_unicas': len(g['alunos_set']),
            'salas_afetadas_str': ', '.join(salas_resumo) if salas_resumo else '-',
            'is_alerta_surto': is_alerta_surto,
            'ultima_data_fmt': g['ultima_data'].strftime('%d/%m/%Y') if g['ultima_data'] else '-',
        })

    doencas_consolidado_list.sort(
        key=lambda x: (x['is_alerta_surto'], x['contagiosa'], x['ocorrencias'], x['criancas_unicas']),
        reverse=True
    )

    doencas_top12 = sorted(doencas_consolidado_list, key=lambda x: x['ocorrencias'], reverse=True)[:12]
    doencas_chart_data = {
        'labels': [x['doenca'][:32] for x in doencas_top12],
        'ocorrencias': [x['ocorrencias'] for x in doencas_top12],
        'criancas': [x['criancas_unicas'] for x in doencas_top12],
        'colors': ['#dc2626' if x['contagiosa'] else '#6366f1' for x in doencas_top12],
    }

    doencas_cards = {
        'total_ocorrencias': len(doencas_registros_list),
        'total_contagiosas': sum(1 for r in doencas_registros_list if r['contagiosa']),
        'doencas_distintas': len(doencas_consolidado_list),
        'criancas_impactadas': len({r['aluno_id'] for r in doencas_registros_list if r['aluno_id']}),
        'alertas_surto_count': len(doencas_alertas_surto),
        'salas_alerta_count': len(salas_em_alerta_set),
    }

    # =========================================================================
    # 6. ABA ESTUDO DE PERMANÊNCIA DA CRIANÇA POR ÓRGÃO (ENTRADA ATÉ SAÍDA)
    # =========================================================================
    orgaos_todos_rel = list(Orgao.objects.all().order_by('-is_central', 'nome'))
    alunos_perm_qs = Aluno.objects.all().select_related('turma', 'orgao', 'orgao_responsavel').order_by('nome')
    if classroom_filter:
        alunos_perm_qs = alunos_perm_qs.filter(
            Q(turma__nome__iexact=classroom_filter) |
            Q(turma__nome__iexact=classroom_clean) |
            Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )
    if status_aluno_filter == 'ativos':
        alunos_perm_qs = alunos_perm_qs.filter(ativo=True)
    elif status_aluno_filter == 'inativos':
        alunos_perm_qs = alunos_perm_qs.filter(ativo=False)

    perm_orgaos_map = {}
    permanencia_criancas_list = []

    for al in alunos_perm_qs:
        dt_ent = al.data_entrada or (timezone.localtime(al.criado_em).date() if al.criado_em else today)
        if dt_ent > today:
            continue  # Ignora pré-matrículas futuras que ainda não iniciaram
        is_desligado_efetivo = (not al.ativo) or (bool(al.data_desligamento) and al.data_desligamento <= today)
        if is_desligado_efetivo and al.data_desligamento:
            dt_saida = al.data_desligamento
            saida_label = dt_saida.strftime('%d/%m/%Y')
            situacao_lbl = 'Desligado'
        else:
            dt_saida = today
            saida_label = f"Ativo ({today.strftime('%d/%m/%Y')})"
            situacao_lbl = 'Ativo'

        if dt_saida < dt_ent:
            dt_saida = dt_ent

        dias_perm = max(1, (dt_saida - dt_ent).days + 1)
        meses_perm = round(dias_perm / 30.4375, 1)

        org_obj = al.orgao or al.orgao_responsavel
        if org_obj:
            org_key = org_obj.id
            org_nome = org_obj.nome
            org_sigla = org_obj.sigla or org_obj.nome
            org_central = bool(org_obj.is_central)
        else:
            org_key = 0
            org_nome = 'Sem Órgão Vinculado'
            org_sigla = 'S/O'
            org_central = False

        if org_key not in perm_orgaos_map:
            perm_orgaos_map[org_key] = {
                'orgao_id': org_key,
                'orgao_nome': org_nome,
                'orgao_sigla': org_sigla,
                'is_central': org_central,
                'dias_list': [],
                'dias_desligados_list': [],
                'ativos': 0,
                'desligados': 0,
            }
        g_org = perm_orgaos_map[org_key]
        g_org['dias_list'].append(dias_perm)
        if is_desligado_efetivo:
            g_org['desligados'] += 1
            g_org['dias_desligados_list'].append(dias_perm)
        else:
            g_org['ativos'] += 1

        if not orgao_filter_rel or (orgao_filter_rel.isdigit() and int(orgao_filter_rel) == org_key):
            turma_nome = al.turma.nome if al.turma else 'Geral'
            turma_style = cores_salas.get(turma_nome.lower().strip(), {'bg': '#f1f5f9', 'color': '#475569', 'border': '#cbd5e1', 'emoji': '🏫'})
            permanencia_criancas_list.append({
                'aluno_id': al.id,
                'aluno_nome': al.nome,
                'turma_nome': turma_nome,
                'turma_style': turma_style,
                'orgao_id': org_key,
                'orgao_nome': org_nome,
                'orgao_sigla': org_sigla,
                'is_central': org_central,
                'data_entrada_iso': dt_ent.isoformat(),
                'data_entrada_fmt': dt_ent.strftime('%d/%m/%Y'),
                'data_saida_iso': dt_saida.isoformat(),
                'data_saida_fmt': saida_label,
                'dias': dias_perm,
                'meses': meses_perm,
                'is_ativo': not is_desligado_efetivo,
                'situacao': situacao_lbl,
            })

    permanencia_orgaos_list = []
    for g_org in perm_orgaos_map.values():
        d_list = g_org['dias_list']
        tot_c = len(d_list)
        if tot_c == 0:
            continue
        media_d = round(sum(d_list) / tot_c, 1)
        media_m = round(media_d / 30.4375, 1)
        mediana_d = statistics.median(d_list)
        mediana_m = round(mediana_d / 30.4375, 1)
        min_d = min(d_list)
        max_d = max(d_list)
        min_m = round(min_d / 30.4375, 1)
        max_m = round(max_d / 30.4375, 1)
        taxa_ret = round((g_org['ativos'] / tot_c) * 100, 1)
        media_desl_m = (
            round((sum(g_org['dias_desligados_list']) / len(g_org['dias_desligados_list'])) / 30.4375, 1)
            if g_org['dias_desligados_list'] else None
        )
        permanencia_orgaos_list.append({
            'orgao_id': g_org['orgao_id'],
            'orgao_nome': g_org['orgao_nome'],
            'orgao_sigla': g_org['orgao_sigla'],
            'is_central': g_org['is_central'],
            'total_criancas': tot_c,
            'ativos': g_org['ativos'],
            'desligados': g_org['desligados'],
            'taxa_retencao': taxa_ret,
            'media_dias': media_d,
            'media_meses': media_m,
            'mediana_meses': mediana_m,
            'min_dias': min_d,
            'max_dias': max_d,
            'min_meses': min_m,
            'max_meses': max_m,
            'media_meses_desligados': media_desl_m,
        })

    # Ordena do órgão com maior média de permanência (em dias) para o menor
    permanencia_orgaos_list.sort(key=lambda x: (x['media_dias'], x['taxa_retencao'], x['total_criancas']), reverse=True)
    for idx_p, item_p in enumerate(permanencia_orgaos_list, start=1):
        item_p['rank'] = idx_p

    permanencia_criancas_list.sort(key=lambda x: (-x['dias'], x['aluno_nome']))

    orgaos_validos_perm = [o for o in permanencia_orgaos_list if o['orgao_id'] != 0]
    lider_tempo_perm = orgaos_validos_perm[0] if orgaos_validos_perm else (permanencia_orgaos_list[0] if permanencia_orgaos_list else None)
    lider_retencao_perm = (
        max(orgaos_validos_perm, key=lambda x: (x['taxa_retencao'], x['media_dias'], x['total_criancas']))
        if orgaos_validos_perm else None
    )
    todos_dias_perm = [c['dias'] for c in permanencia_criancas_list]
    media_geral_dias_perm = round(sum(todos_dias_perm) / len(todos_dias_perm), 1) if todos_dias_perm else 0.0
    media_geral_meses_perm = round(media_geral_dias_perm / 30.4375, 1) if todos_dias_perm else 0.0

    permanencia_cards = {
        'lider_tempo': lider_tempo_perm,
        'lider_retencao': lider_retencao_perm,
        'media_geral_dias': media_geral_dias_perm,
        'media_geral_meses': media_geral_meses_perm,
        'total_criancas': len(permanencia_criancas_list),
        'total_ativos': sum(1 for c in permanencia_criancas_list if c['is_ativo']),
        'total_desligados': sum(1 for c in permanencia_criancas_list if not c['is_ativo']),
        'total_orgaos': len(permanencia_orgaos_list),
    }

    permanencia_chart_data = {
        'labels': [o['orgao_sigla'][:22] for o in permanencia_orgaos_list],
        'media_meses': [o['media_meses'] for o in permanencia_orgaos_list],
        'taxa_retencao': [o['taxa_retencao'] for o in permanencia_orgaos_list],
        'total_criancas': [o['total_criancas'] for o in permanencia_orgaos_list],
    }

    # =========================================================================
    # 7. ABA RESPONSÁVEIS (NOME E CPF) — EXCETO VÍNCULO COM O MS
    # =========================================================================
    alunos_resp_qs = Aluno.objects.all().select_related(
        'turma', 'orgao', 'orgao_responsavel', 'orgao_responsavel_2'
    ).order_by('nome')
    if classroom_filter:
        alunos_resp_qs = alunos_resp_qs.filter(
            Q(turma__nome__iexact=classroom_filter) |
            Q(turma__nome__iexact=classroom_clean) |
            Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )
    if status_aluno_filter == 'ativos':
        alunos_resp_qs = alunos_resp_qs.filter(ativo=True)
    elif status_aluno_filter == 'inativos':
        alunos_resp_qs = alunos_resp_qs.filter(ativo=False)

    orgaos_nao_ms_list = [o for o in orgaos_todos_rel if not _is_orgao_ministerio_saude(o)]
    responsaveis_nao_ms_list = []
    criancas_nao_ms_set = set()
    orgaos_nao_ms_repr_set = set()
    com_cpf_count = 0

    for al in alunos_resp_qs:
        # Exclui crianças vinculadas ao Ministério da Saúde (Órgão Central / MS)
        if _is_orgao_ministerio_saude(al.orgao):
            continue

        turma_nome = al.turma.nome if al.turma else 'Geral'
        turma_style = cores_salas.get(turma_nome.lower().strip(), {'bg': '#f1f5f9', 'color': '#475569', 'border': '#cbd5e1', 'emoji': '🏫'})
        status_al_str = 'Ativo' if al.ativo else 'Inativo'
        orgao_crianca_str = (al.orgao.sigla or al.orgao.nome) if al.orgao else 'Sem Órgão'

        candidatos_resp = [
            (
                '1º Responsável',
                (al.nome_responsavel or '').strip(),
                (al.cpf_responsavel or '').strip(),
                (al.telefone_responsavel or '').strip(),
                (al.email_responsavel or '').strip(),
                al.orgao_responsavel or al.orgao,
            ),
        ]
        if any([
            (al.nome_responsavel_2 or '').strip(),
            (al.cpf_responsavel_2 or '').strip(),
            (al.telefone_responsavel_2 or '').strip(),
            (al.email_responsavel_2 or '').strip(),
        ]):
            candidatos_resp.append((
                '2º Responsável',
                (al.nome_responsavel_2 or '').strip(),
                (al.cpf_responsavel_2 or '').strip(),
                (al.telefone_responsavel_2 or '').strip(),
                (al.email_responsavel_2 or '').strip(),
                al.orgao_responsavel_2 or al.orgao,
            ))

        for vinculo_lbl, nome_r, cpf_r, tel_r, email_r, org_r in candidatos_resp:
            # Exclui qualquer responsável cujo órgão de lotação seja o Ministério da Saúde
            if _is_orgao_ministerio_saude(org_r):
                continue
            if not nome_r and not cpf_r:
                continue
            if orgao_filter_rel and orgao_filter_rel.isdigit():
                if not org_r or org_r.id != int(orgao_filter_rel):
                    continue

            org_r_nome = org_r.nome if org_r else 'Sem Órgão Vinculado'
            org_r_sigla = (org_r.sigla or org_r.nome) if org_r else 'S/O'
            criancas_nao_ms_set.add(al.id)
            if org_r:
                orgaos_nao_ms_repr_set.add(org_r.id)
            if cpf_r:
                com_cpf_count += 1

            responsaveis_nao_ms_list.append({
                'aluno_id': al.id,
                'nome_responsavel': nome_r or 'Não informado',
                'cpf_responsavel': cpf_r,
                'vinculo': vinculo_lbl,
                'orgao_nome': org_r_nome,
                'orgao_sigla': org_r_sigla,
                'orgao_crianca': orgao_crianca_str,
                'aluno_nome': al.nome,
                'turma_nome': turma_nome,
                'turma_style': turma_style,
                'is_aluno_ativo': al.ativo,
                'aluno_status_display': status_al_str,
                'telefone': tel_r,
                'email': email_r,
            })

    responsaveis_nao_ms_list.sort(key=lambda x: (x['orgao_sigla'], x['nome_responsavel'], x['aluno_nome']))
    responsaveis_nao_ms_cards = {
        'total_responsaveis': len(responsaveis_nao_ms_list),
        'total_criancas': len(criancas_nao_ms_set),
        'com_cpf': com_cpf_count,
        'sem_cpf': max(0, len(responsaveis_nao_ms_list) - com_cpf_count),
        'total_orgaos': len(orgaos_nao_ms_repr_set),
    }

    context = {
        'today': today.isoformat(),
        'current_year': current_year,
        'date_start': date_start.isoformat(),
        'date_end': date_end.isoformat(),
        'active_tab_nav': active_tab,
        'classroom_filter': classroom_filter,
        'student_id_filter': int(student_id_filter) if student_id_filter else '',
        'justified_filter': justified_filter,
        'status_aluno_filter': status_aluno_filter,
        'orgao_filter_rel': int(orgao_filter_rel) if orgao_filter_rel.isdigit() else '',
        'apenas_contagiosas_filter': apenas_contagiosas_filter,
        'origem_doenca_filter': origem_doenca_filter,
        'turmas': turmas_qs,
        'orgaos_todos': orgaos_todos_rel,
        'orgaos_nao_ms': orgaos_nao_ms_list,
        'all_students': all_students_qs,

        # ==========================================
        # 1. DADOS ABA FALTAS
        # ==========================================
        'faltas_cards': {
            'total_periodo': total_faltas_periodo,
            'justificadas_periodo': total_justificadas_periodo,
            'nao_justificadas_periodo': total_nao_justificadas_periodo,
            'total_ano': total_faltas_ano_geral or total_faltas_periodo,
            'criancas_impactadas': len(criancas_impactadas_faltas_set),
            'limite_10_ano': alunos_limite_10_count,
            'alunos_limite_10': alunos_limite_10_count,
            'alunos_limite_10_nomes': alunos_limite_10_nomes,
        },
        'faltas_tabela': faltas_tabela_list,

        # ==========================================
        # 2. DADOS ABA ATRASOS
        # ==========================================
        'perfil_atraso_filter': perfil_atraso_filter,
        'atrasos_counts': {
            'todos_atraso': count_todos_atraso,
            'zero_atrasos': count_zero_atrasos,
            'sem_nao_justificados': count_sem_nao_justificados,
            'mais_1_injustificado': count_mais_1_injustificado,
            'sem_justificados': count_sem_justificados,
            'todos_alunos': count_todos_alunos,
        },
        'atrasos_cards': {
            'total_periodo': total_atrasos_periodo,
            'justificados_periodo': total_justificados_atrasos_periodo,
            'nao_justificados_periodo': total_nao_justificados_atrasos_periodo,
            'total_ano': total_atrasos_ano_geral,
            'criancas_impactadas': len(criancas_impactadas_atrasos_set),
            'count_zero_atrasos': count_zero_atrasos,
            'count_mais_1_injustificado': count_mais_1_injustificado,
        },
        'atrasos_tabela': atrasos_tabela_list,

        # ==========================================
        # 3. DADOS ABA FREQUÊNCIA VS MATRICULADOS
        # ==========================================
        'freq_cards': {
            'dias_com_chamada': dias_com_chamada_count,
            'total_matriculados': max_matriculados_periodo,
            'media_presentes_dia': media_presentes_dia,
            'frequencia_media': frequencia_media_taxa,
        },
        'consolidado_sistema': consolidado_sistema,
        'freq_chart_json': json.dumps({
            'labels': freq_mes_labels,
            'presentes': freq_mes_presentes,
            'ausentes': freq_mes_ausentes,
            'matriculados': freq_mes_matriculados,
        }),
        'freq_tabela': freq_tabela_list,
        'historical_data': historical_formatted_list,
        'available_years': available_years,
        'historical_by_year_json': json.dumps(historical_by_year_map),

        # ==========================================
        # 4. DADOS ABA MATRÍCULA / DESLIGAMENTOS
        # ==========================================
        'matriculas_cards': {
            'novas_matriculas': novas_mat_qs.count(),
            'desligamentos_realizados': deslig_realizados_qs.count(),
            'desligamentos_previstos': deslig_previstos_qs.count() if deslig_previstos_qs.exists() else all_deslig_previstos_year_qs.count(),
            'total_matriculados_ativos': total_matriculados_ativos,
        },
        'novas_matriculas_modal_list': novas_mat_qs,
        'deslig_realizados_modal_list': deslig_realizados_qs,
        'deslig_previstos_modal_list': deslig_previstos_qs if deslig_previstos_qs.exists() else all_deslig_previstos_year_qs,
        'mat_evolucao_chart_json': json.dumps({
            'labels': mat_evolucao_labels,
            'entradas': mat_evolucao_entradas,
            'saidas_real': mat_evolucao_saidas_real,
            'saidas_prev': mat_evolucao_saidas_prev,
        }),
        'mat_tabela': mat_tabela_list,

        # ==========================================
        # 5. DADOS ABA DOENÇAS (FALTAS & ATESTADOS POR DOENÇA)
        # ==========================================
        'doencas_cards': doencas_cards,
        'doencas_alertas_surto': doencas_alertas_surto,
        'doencas_consolidado': doencas_consolidado_list,
        'doencas_registros': doencas_registros_list,
        'doencas_chart_json': json.dumps(doencas_chart_data),

        # ==========================================
        # 6. DADOS ABA PERMANÊNCIA POR ÓRGÃO
        # ==========================================
        'permanencia_cards': permanencia_cards,
        'permanencia_orgaos': permanencia_orgaos_list,
        'permanencia_criancas': permanencia_criancas_list,
        'permanencia_chart_json': json.dumps(permanencia_chart_data),

        # ==========================================
        # 7. DADOS ABA RESPONSÁVEIS EXCETO MS (NOME & CPF)
        # ==========================================
        'responsaveis_nao_ms_cards': responsaveis_nao_ms_cards,
        'responsaveis_nao_ms_tabela': responsaveis_nao_ms_list,

        'active_tab': 'reports',
        'active_module': None,
    }
    return context


@login_required
def relatorios_view(request):
    """
    Página de Registros e Exportação (/relatorios/) com as 4 abas analíticas completas:
    1. Relatório de Faltas
    2. Relatório de Atrasos
    3. Frequência vs Matriculados
    4. Matrícula / Desligamentos
    """
    if request.method == 'POST' and request.POST.get('action') == 'add_historical_frequency':
        month_year = request.POST.get('month_year')
        enrolled = request.POST.get('enrolled')
        present = request.POST.get('present')
        if month_year and enrolled and present:
            try:
                enrolled = int(enrolled)
                present = int(present)
                parts = month_year.split('-')
                ano = int(parts[0])
                mes = int(parts[1])
                absences = max(0, enrolled - present)
                taxa = round((present / enrolled) * 100, 1) if enrolled > 0 else 0.0

                from presencas.models import HistoricoFrequenciaMensal
                HistoricoFrequenciaMensal.objects.update_or_create(
                    mes_ano=month_year,
                    defaults={
                        'ano': ano,
                        'mes': mes,
                        'matriculados': enrolled,
                        'presentes_media': present,
                        'ausentes_media': absences,
                        'taxa_frequencia': taxa,
                        'observacao': f"Lançamento manual de histórico ({month_year})"
                    }
                )
                from django.contrib import messages
                messages.success(request, f"Dados históricos para {month_year} salvos no banco com sucesso!")
            except Exception as e:
                from django.contrib import messages
                messages.error(request, f"Erro ao salvar histórico no banco: {str(e)}")
        return redirect('/relatorios/?tab=frequencia')

    context = build_relatorios_context(request)

    # =========================================================================
    # EXPORTAÇÃO EM PLANILHA CSV FORMATADA
    # =========================================================================
    if request.GET.get('export') == 'csv':
        import csv
        from django.http import HttpResponse

        active_tab = request.GET.get('tab', 'faltas')
        date_start = context.get('date_start')
        date_end = context.get('date_end')

        response = HttpResponse(content_type='text/csv; charset=utf-8-sig')
        filename = f"relatorio_seami_{active_tab}_{date_start}_{date_end}.csv"
        response['Content-Disposition'] = f'attachment; filename="{filename}"'

        writer = csv.writer(response, delimiter=';')

        if active_tab == 'faltas':
            writer.writerow(['Data', 'Criança', 'Status do Aluno', 'Sala', 'Tipo de Falta', 'Justificativa / Motivo', 'Responsável', 'Telefone', 'Faltas no Ano'])
            for row in context['faltas_tabela']:
                writer.writerow([
                    row['data'].strftime('%d/%m/%Y'),
                    row['aluno'].nome if row.get('aluno') else row.get('aluno_nome', ''),
                    row.get('aluno_status_display', 'Ativo'),
                    row['turma'].nome if row.get('turma') else row.get('turma_nome', ''),
                    row['tipo_falta'],
                    row['motivo'],
                    row['responsavel'],
                    row['telefone_responsavel'] or '',
                    row['faltas_no_ano']
                ])
        elif active_tab == 'atrasos':
            writer.writerow(['Criança', 'Status do Aluno', 'Sala', 'Perfil de Pontualidade', 'Atrasos Registrados (Período)', 'Justificados', 'Não Justificados', 'Total no Ano', 'Responsável', 'Telefone'])
            for row in context['atrasos_tabela']:
                writer.writerow([
                    row.get('aluno_nome', ''),
                    row.get('aluno_status_display', 'Ativo'),
                    row.get('turma_nome', ''),
                    row.get('perfil_label', ''),
                    row.get('atrasos_registrados', 0),
                    row.get('justificados_periodo', 0),
                    row.get('nao_justificados_periodo', 0),
                    row.get('atrasos_no_ano', 0),
                    row.get('responsavel', ''),
                    row.get('telefone_responsavel', ''),
                ])
        elif active_tab == 'frequencia':
            writer.writerow(['Data / Mês', 'Tipo / Origem', 'Alunos Matriculados (Máxima)', 'Alunos Presentes (Média)', 'Faltas / Ausentes', 'Frequência (%)'])
            for row in context['freq_tabela']:
                writer.writerow([
                    row['data'].strftime('%d/%m/%Y'),
                    'Diário de Classe (Dia)',
                    row['matriculados'],
                    row['presentes'],
                    row['faltas'],
                    f"{row['taxa']}%"
                ])
            for h in context['historical_data']:
                writer.writerow([
                    h['month_formatted'],
                    h.get('origem_label', 'Histórico'),
                    h['enrolled'],
                    h['present'],
                    h['absences'],
                    f"{h['percentage']}%"
                ])
        elif active_tab == 'matriculas':
            writer.writerow(['Mês / Ano', 'Turma', 'Novas Matrículas (+)', 'Deslig. Realizados (-)', 'Deslig. Previstos (⏳)', 'Matriculados Ativos no Mês'])
            for row in context['mat_tabela']:
                writer.writerow([
                    row['mes_ano'],
                    row['turma'].nome if row.get('turma') else '',
                    row['novas_matriculas'],
                    row['deslig_realizados'],
                    row['deslig_previstos'],
                    row['matriculados_ativos']
                ])
        elif active_tab == 'doencas':
            writer.writerow(['Doença / Diagnóstico', 'Potencial Contagioso', 'Categoria de Risco', 'CID(s)', 'Ocorrências', 'Atestados', 'Faltas', 'Enfermaria', 'Dias de Afastamento', 'Crianças Únicas', 'Salas Afetadas', 'Alerta de Surto'])
            for row in context['doencas_consolidado']:
                writer.writerow([
                    row['doenca'],
                    'Sim' if row['contagiosa'] else 'Não',
                    row['categoria_risco'],
                    row['cids_str'],
                    row['ocorrencias'],
                    row['atestados_count'],
                    row['faltas_count'],
                    row['enfermaria_count'],
                    row['dias_afastamento'],
                    row['criancas_unicas'],
                    row['salas_afetadas_str'],
                    'SIM - MONITORAR' if row['is_alerta_surto'] else 'Não',
                ])
        elif active_tab == 'permanencia':
            writer.writerow(['Ranking', 'Órgão', 'Sigla', 'Total Crianças', 'Ativas', 'Desligadas', 'Taxa Retenção Ativa (%)', 'Permanência Média (Meses)', 'Permanência Média (Dias)', 'Mediana (Meses)', 'Mínima (Meses)', 'Máxima (Meses)'])
            for row in context['permanencia_orgaos']:
                writer.writerow([
                    row['rank'],
                    row['orgao_nome'],
                    row['orgao_sigla'],
                    row['total_criancas'],
                    row['ativos'],
                    row['desligados'],
                    f"{row['taxa_retencao']}%",
                    row['media_meses'],
                    row['media_dias'],
                    row['mediana_meses'],
                    row['min_meses'],
                    row['max_meses'],
                ])
        elif active_tab == 'responsaveis_nao_ms':
            writer.writerow(['Nome do Responsável', 'CPF', 'Vínculo', 'Órgão do Responsável', 'Sigla', 'Criança', 'Sala / Turma', 'Status Matrícula', 'Telefone', 'E-mail'])
            for row in context['responsaveis_nao_ms_tabela']:
                writer.writerow([
                    row['nome_responsavel'],
                    row['cpf_responsavel'] or 'Não informado',
                    row['vinculo'],
                    row['orgao_nome'],
                    row['orgao_sigla'],
                    row['aluno_nome'],
                    f"Sala {row['turma_nome']}",
                    row['aluno_status_display'],
                    row['telefone'],
                    row['email'],
                ])

        return response

    return render(request, 'core/relatorios.html', context)


@login_required
@diretor_required
def central_exportacao_view(request):
    """
    Central Administrativa de Exportação de Dados do SEAMI-App.
    Exclusivo para Diretores e Master Admins.
    Permite download direto em CSV (Excel) e JSON de todas as entidades do sistema.
    """
    from django.contrib import messages
    from accounts.models import User, ConviteUsuario
    from presencas.models import (
        Turma, Aluno, DiarioDeClasse, RegistroPresenca, 
        OcorrenciaCaderno, TipoOcorrencia, AtendimentoEnfermaria
    )

    if request.method == 'POST':
        action = request.POST.get('action')

        # 1. RESTAURAÇÃO TOTAL DO BANCO DE DADOS (SUBSTITUIÇÃO COMPLETA)
        if action == 'restore_full_database':
            confirmation = request.POST.get('confirmation_text', '').strip().upper()
            if confirmation != 'RESTAURAR':
                messages.error(request, "Confirmação inválida. Digite exatamente 'RESTAURAR' para autorizar a substituição do banco.")
                return redirect('exportacao')

            uploaded_file = request.FILES.get('backup_file')
            if not uploaded_file:
                messages.error(request, "Por favor, selecione o arquivo JSON de backup completo.")
                return redirect('exportacao')

            import tempfile, os
            from django.core.management import call_command
            from presencas.services import sync_historical_frequency_from_supabase

            try:
                # Salva arquivo temporário
                with tempfile.NamedTemporaryFile(delete=False, suffix='.json', mode='wb') as tmp:
                    for chunk in uploaded_file.chunks():
                        tmp.write(chunk)
                    tmp_path = tmp.name

                try:
                    # Executa o loaddata nativo do Django
                    call_command('loaddata', tmp_path, verbosity=1)
                    # Sincroniza a série histórica
                    try:
                        sync_historical_frequency_from_supabase()
                    except Exception:
                        pass

                    messages.success(
                        request,
                        "🎉 BANCO DE DADOS COMPLETO RESTAURADO COM SUCESSO! "
                        "Todos os registros, diários, frequências, amamentações e atendimentos clínicos foram sincronizados no PostgreSQL."
                    )
                finally:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)

            except Exception as e:
                messages.error(request, f"Erro ao restaurar banco completo: {str(e)}")

            return redirect('exportacao')

        # 2. RESTAURAÇÃO PARCIAL / IMPORTAÇÃO POR MÓDULO (ORDEM SEQUENCIAL)
        elif action == 'import_backup':
            entity = request.POST.get('entity')
            uploaded_file = request.FILES.get('file')
            if not uploaded_file:
                messages.error(request, "Por favor, selecione um arquivo CSV ou JSON para importar.")
                return redirect('exportacao')

            try:
                from .import_service import process_backup_import
                created, updated = process_backup_import(uploaded_file, entity, request.user)
                entity_labels = {
                    'turmas': 'Turmas & Salas',
                    'alunos': 'Crianças & Matrículas',
                    'presencas': 'Registros de Frequência (Chamadas)',
                    'ocorrencias': 'Caderno SEAMI (Ocorrências)',
                    'amamentacao': 'Espaço Materno · Sala de Amamentação',
                    'extracao': 'Espaço Materno · Sala de Extração',
                    'enfermaria': 'Enfermaria (Atendimentos Clínicos)',
                }
                lbl = entity_labels.get(entity, entity.title())
                messages.success(
                    request,
                    f"Importação de {lbl} concluída com sucesso! "
                    f"({created} criados, {updated} atualizados)."
                )
            except Exception as e:
                messages.error(request, f"Erro ao processar importação: {str(e)}")

            return redirect('exportacao')

    download = request.GET.get('download')
    fmt = request.GET.get('format', 'csv').lower()

    if download:
        timestamp = timezone.now().strftime("%Y%m%d_%H%M%S")

        # 0. EXPORTAÇÃO GLOBAL DO BANCO DE DADOS COMPLETO (DJANGO FIXTURE)
        if download == 'full_dump':
            import tempfile, os
            from django.core.management import call_command

            with tempfile.NamedTemporaryFile(delete=False, suffix='.json', mode='w', encoding='utf-8') as tmp:
                tmp_path = tmp.name

            try:
                call_command(
                    'dumpdata',
                    natural_foreign=True,
                    natural_primary=True,
                    exclude=['contenttypes', 'auth.Permission'],
                    indent=2,
                    output=tmp_path
                )
                with open(tmp_path, 'rb') as f:
                    file_content = f.read()
            finally:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)

            resp = HttpResponse(file_content, content_type="application/json; charset=utf-8")
            resp['Content-Disposition'] = f'attachment; filename="seami_backup_completo_{timestamp}.json"'
            return resp

        # 1. ORDEM 1: TURMAS & SALAS
        elif download == 'turmas':
            qs = Turma.objects.prefetch_related('professores', 'alunos').order_by('nome')
            if fmt == 'json':
                data = [
                    {
                        "id": t.id,
                        "nome": t.nome,
                        "faixa_etaria": t.faixa_etaria,
                        "ativo": t.ativo,
                        "total_alunos": t.alunos.count(),
                        "professores": [p.get_full_name() or p.username for p in t.professores.all()],
                    }
                    for t in qs
                ]
                resp = HttpResponse(json.dumps(data, indent=2, ensure_ascii=False), content_type="application/json; charset=utf-8")
                resp['Content-Disposition'] = f'attachment; filename="1_turmas_seami_{timestamp}.json"'
                return resp
            else:
                resp = HttpResponse(content_type="text/csv; charset=utf-8-sig")
                resp['Content-Disposition'] = f'attachment; filename="1_turmas_seami_{timestamp}.csv"'
                w = csv.writer(resp, delimiter=";")
                w.writerow(["ID", "Nome da Turma", "Faixa Etária", "Total de Alunos", "Professores Responsáveis", "Status Ativo"])
                for t in qs:
                    profs = ", ".join([p.get_full_name() or p.username for p in t.professores.all()])
                    w.writerow([t.id, t.nome, t.faixa_etaria, t.alunos.count(), profs, "Sim" if t.ativo else "Não"])
                return resp

        # 2. ORDEM 2: CRIANÇAS & MATRÍCULAS (ALUNOS)
        elif download == 'alunos':
            qs = Aluno.objects.select_related('turma').order_by('turma__nome', 'nome')
            if fmt == 'json':
                data = [
                    {
                        "id": a.id,
                        "nome": a.nome,
                        "turma_id": a.turma_id,
                        "turma": a.turma.nome if a.turma else "",
                        "turno": a.get_turno_display(),
                        "data_nascimento": a.data_nascimento.strftime("%d/%m/%Y") if a.data_nascimento else "",
                        "data_entrada": a.data_entrada.strftime("%d/%m/%Y") if a.data_entrada else "",
                        "data_desligamento": a.data_desligamento.strftime("%d/%m/%Y") if a.data_desligamento else "",
                        "ativo": a.ativo,
                        "has_acompanhamento": a.has_acompanhamento,
                        "acompanhamento_obs": a.acompanhamento_obs,
                        "acompanhamento_dias": a.acompanhamento_dias,
                        "alergias": a.alergias or "",
                        "restricoes_alimentares": a.restricoes_alimentares or "",
                        "comorbidades": a.comorbidades or "",
                        "nome_responsavel": a.nome_responsavel,
                        "cpf_responsavel": a.cpf_responsavel,
                        "telefone_responsavel": a.telefone_responsavel,
                        "email_responsavel": a.email_responsavel,
                        "nome_responsavel_2": a.nome_responsavel_2,
                        "cpf_responsavel_2": a.cpf_responsavel_2,
                        "telefone_responsavel_2": a.telefone_responsavel_2,
                        "email_responsavel_2": a.email_responsavel_2,
                    }
                    for a in qs
                ]
                resp = HttpResponse(json.dumps(data, indent=2, ensure_ascii=False), content_type="application/json; charset=utf-8")
                resp['Content-Disposition'] = f'attachment; filename="2_alunos_seami_{timestamp}.json"'
                return resp
            else:
                resp = HttpResponse(content_type="text/csv; charset=utf-8-sig")
                resp['Content-Disposition'] = f'attachment; filename="2_alunos_seami_{timestamp}.csv"'
                w = csv.writer(resp, delimiter=";")
                w.writerow([
                    "ID", "Nome da Criança", "Turma ID", "Turma / Sala", "Turno", "Data de Nascimento",
                    "Data de Entrada", "Data de Desligamento", "Status Ativo", "Acompanhamento Especial",
                    "Observações Acompanhamento", "Dias de Acompanhamento", "Alergias", "Restrições Alimentares", "Comorbidades",
                    "Nome do Responsável", "CPF do Responsável", "Telefone do Responsável", "E-mail do Responsável",
                    "Nome do 2º Responsável", "CPF do 2º Responsável", "Telefone do 2º Responsável", "E-mail do 2º Responsável"
                ])
                for a in qs:
                    w.writerow([
                        a.id,
                        a.nome,
                        a.turma_id or "",
                        a.turma.nome if a.turma else "",
                        a.get_turno_display(),
                        a.data_nascimento.strftime("%d/%m/%Y") if a.data_nascimento else "",
                        a.data_entrada.strftime("%d/%m/%Y") if a.data_entrada else "",
                        a.data_desligamento.strftime("%d/%m/%Y") if a.data_desligamento else "",
                        "Sim" if a.ativo else "Não",
                        "Sim" if a.has_acompanhamento else "Não",
                        a.acompanhamento_obs,
                        a.acompanhamento_dias,
                        a.alergias or "",
                        a.restricoes_alimentares or "",
                        a.comorbidades or "",
                        a.nome_responsavel,
                        a.cpf_responsavel,
                        a.telefone_responsavel,
                        a.email_responsavel,
                        a.nome_responsavel_2,
                        a.cpf_responsavel_2,
                        a.telefone_responsavel_2,
                        a.email_responsavel_2,
                    ])
                return resp

        # 3. ORDEM 3: REGISTROS DE FREQUÊNCIA (CHAMADAS)
        elif download == 'presencas':
            qs = RegistroPresenca.objects.select_related('aluno', 'turma', 'registrado_por').order_by('-data', 'turma__nome', 'aluno__nome')
            if fmt == 'json':
                data = [
                    {
                        "id": r.id,
                        "data": r.data.strftime("%d/%m/%Y"),
                        "turma_id": r.turma_id,
                        "turma": r.turma.nome if r.turma else "",
                        "aluno_id": r.aluno_id,
                        "aluno": r.aluno.nome if r.aluno else "",
                        "status": r.get_status_display(),
                        "status_key": r.status,
                        "status_matutino": r.status_matutino,
                        "status_vespertino": r.status_vespertino,
                        "observacao": r.observacao,
                        "registrado_por": r.registrado_por_display,
                        "criado_em": timezone.localtime(r.criado_em).strftime("%d/%m/%Y %H:%M:%S") if r.criado_em else "",
                    }
                    for r in qs
                ]
                resp = HttpResponse(json.dumps(data, indent=2, ensure_ascii=False), content_type="application/json; charset=utf-8")
                resp['Content-Disposition'] = f'attachment; filename="3_registros_presenca_seami_{timestamp}.json"'
                return resp
            else:
                resp = HttpResponse(content_type="text/csv; charset=utf-8-sig")
                resp['Content-Disposition'] = f'attachment; filename="3_registros_presenca_seami_{timestamp}.csv"'
                w = csv.writer(resp, delimiter=";")
                w.writerow(["ID", "Data", "Turma ID", "Turma", "Aluno ID", "Aluno", "Status de Presença", "Status Matutino", "Status Vespertino", "Observação", "Registrado por", "Criado em"])
                for r in qs:
                    w.writerow([
                        r.id,
                        r.data.strftime("%d/%m/%Y"),
                        r.turma_id or "",
                        r.turma.nome if r.turma else "",
                        r.aluno_id or "",
                        r.aluno.nome if r.aluno else "",
                        r.get_status_display(),
                        r.get_status_matutino_display() if hasattr(r, 'get_status_matutino_display') else r.status_matutino,
                        r.get_status_vespertino_display() if hasattr(r, 'get_status_vespertino_display') else r.status_vespertino,
                        r.observacao,
                        r.registrado_por_display,
                        timezone.localtime(r.criado_em).strftime("%d/%m/%Y %H:%M:%S") if r.criado_em else "",
                    ])
                return resp

        # 4. ORDEM 4: CADERNO SEAMI (OCORRÊNCIAS: ATESTADOS, FALTAS, ATRASOS, SAÍDAS)
        elif download == 'ocorrencias':
            qs = OcorrenciaCaderno.objects.exclude(tipo=TipoOcorrencia.AMAMENTACAO).select_related('aluno', 'turma', 'registrado_por').order_by('-data', '-criado_em')
            if fmt == 'json':
                data = [
                    {
                        "id": o.id,
                        "tipo": o.get_tipo_display(),
                        "tipo_raw": o.tipo,
                        "aluno_id": o.aluno_id,
                        "aluno": o.aluno.nome if o.aluno else "",
                        "turma_id": o.turma_id,
                        "turma": o.turma.nome if o.turma else "",
                        "data_inicio": o.data.strftime("%d/%m/%Y"),
                        "data_fim": o.data_fim.strftime("%d/%m/%Y") if o.data_fim else "",
                        "periodo": o.periodo_formatado,
                        "horario": str(o.horario) if o.horario else "",
                        "horario_retorno": str(o.horario_retorno) if o.horario_retorno else "",
                        "justificado": o.justificado,
                        "avisado_pais": o.avisado_pais,
                        "cid": o.cid,
                        "motivo": o.motivo,
                        "quantidade": o.quantidade,
                        "observacao": o.observacao,
                        "registrado_por": o.registrado_por_display,
                    }
                    for o in qs
                ]
                resp = HttpResponse(json.dumps(data, indent=2, ensure_ascii=False), content_type="application/json; charset=utf-8")
                resp['Content-Disposition'] = f'attachment; filename="4_caderno_seami_ocorrencias_{timestamp}.json"'
                return resp
            else:
                resp = HttpResponse(content_type="text/csv; charset=utf-8-sig")
                resp['Content-Disposition'] = f'attachment; filename="4_caderno_seami_ocorrencias_{timestamp}.csv"'
                w = csv.writer(resp, delimiter=";")
                w.writerow([
                    "ID", "Tipo de Ocorrência", "Aluno ID", "Aluno", "Turma ID", "Turma", "Data Início", "Data Fim",
                    "Período Formatado", "Horário", "Retorno", "Justificado", "Avisado Pais", "CID", "Motivo", "Quantidade", "Observação", "Registrado por"
                ])
                for o in qs:
                    w.writerow([
                        o.id,
                        o.get_tipo_display(),
                        o.aluno_id or "",
                        o.aluno.nome if o.aluno else "",
                        o.turma_id or "",
                        o.turma.nome if o.turma else "",
                        o.data.strftime("%d/%m/%Y"),
                        o.data_fim.strftime("%d/%m/%Y") if o.data_fim else "",
                        o.periodo_formatado,
                        str(o.horario) if o.horario else "",
                        str(o.horario_retorno) if o.horario_retorno else ("Sim" if o.retorna else "Não"),
                        "Sim" if o.justificado else "Não",
                        "Sim" if o.avisado_pais else "Não",
                        o.cid,
                        o.motivo,
                        o.quantidade,
                        o.observacao,
                        o.registrado_por_display,
                    ])
                return resp

        # 5. ORDEM 5: ESPAÇO MATERNO - SALA DE AMAMENTAÇÃO E SALA DE EXTRAÇÃO
        elif download in ['amamentacao', 'extracao']:
            target_cls = RegistroExtracao if download == 'extracao' else RegistroAmamentacao
            file_slug = '5b_sala_extracao_seami' if download == 'extracao' else '5_amamentacao_seami'
            qs = target_cls.objects.select_related('registrado_por').order_by('-data')
            if fmt == 'json':
                data = [
                    {
                        "id": r.id,
                        "data": r.data.strftime("%d/%m/%Y"),
                        "quantidade": r.quantidade,
                        "ano": r.ano,
                        "mes": r.mes,
                        "observacao": r.observacao,
                        "attachment_name": r.attachment_name or "",
                        "registrado_por": r.registrado_por_display,
                        "criado_em": timezone.localtime(r.criado_em).strftime("%d/%m/%Y %H:%M:%S") if r.criado_em else "",
                    }
                    for r in qs
                ]
                resp = HttpResponse(json.dumps(data, indent=2, ensure_ascii=False), content_type="application/json; charset=utf-8")
                resp['Content-Disposition'] = f'attachment; filename="{file_slug}_{timestamp}.json"'
                return resp
            else:
                resp = HttpResponse(content_type="text/csv; charset=utf-8-sig")
                resp['Content-Disposition'] = f'attachment; filename="{file_slug}_{timestamp}.csv"'
                w = csv.writer(resp, delimiter=";")
                w.writerow(["ID", "Data", "Quantidade", "Ano", "Mês", "Observação", "Anexo", "Registrado por", "Criado em"])
                for r in qs:
                    w.writerow([
                        r.id,
                        r.data.strftime("%d/%m/%Y"),
                        r.quantidade,
                        r.ano,
                        r.mes,
                        r.observacao,
                        r.attachment_name or "",
                        r.registrado_por_display,
                        timezone.localtime(r.criado_em).strftime("%d/%m/%Y %H:%M:%S") if r.criado_em else "",
                    ])
                return resp

        # 6. ORDEM 6: REGISTROS DA ENFERMARIA & SAÚDE ESCOLAR
        elif download == 'enfermaria':
            qs = AtendimentoEnfermaria.objects.ativos().select_related('aluno', 'aluno__turma', 'registrado_por').order_by('-data_atendimento', '-horario')
            if fmt == 'json':
                data = [
                    {
                        "id": at.id,
                        "aluno_id": at.aluno_id,
                        "aluno_nome": at.aluno.nome,
                        "turma_id": at.aluno.turma_id,
                        "turma_nome": at.aluno.turma.nome if at.aluno.turma else "",
                        "data_atendimento": at.data_atendimento.strftime("%d/%m/%Y"),
                        "horario": at.horario.strftime("%H:%M") if at.horario else "",
                        "motivo": at.motivo,
                        "motivo_detalhado": at.motivo_detalhado or "",
                        "cid": at.cid or "",
                        "saida_imediata": at.saida_imediata,
                        "retornara_dia_seguinte": at.retornara_dia_seguinte,
                        "data_retorno_prevista": at.data_retorno_prevista.strftime("%d/%m/%Y") if at.data_retorno_prevista else "",
                        "observacoes_medicas": at.observacoes_medicas or "",
                        "registrado_por": at.registrado_por_display,
                        "criado_em": timezone.localtime(at.criado_em).strftime("%d/%m/%Y %H:%M:%S") if at.criado_em else "",
                    }
                    for at in qs
                ]
                resp = HttpResponse(json.dumps(data, indent=2, ensure_ascii=False), content_type="application/json; charset=utf-8")
                resp['Content-Disposition'] = f'attachment; filename="6_enfermaria_seami_{timestamp}.json"'
                return resp
            else:
                resp = HttpResponse(content_type="text/csv; charset=utf-8-sig")
                resp['Content-Disposition'] = f'attachment; filename="6_enfermaria_seami_{timestamp}.csv"'
                w = csv.writer(resp, delimiter=";")
                w.writerow([
                    "ID", "Data", "Horário", "Aluno ID", "Nome da Criança", "Turma ID", "Turma",
                    "Motivo Principal", "Motivo Detalhado", "CID", "Saída Imediata", "Retorna no Dia Seguinte",
                    "Data Prevista Retorno", "Observações Médicas / Conduta", "Registrado por", "Criado em"
                ])
                for at in qs:
                    w.writerow([
                        at.id,
                        at.data_atendimento.strftime("%d/%m/%Y"),
                        at.horario.strftime("%H:%M") if at.horario else "",
                        at.aluno_id,
                        at.aluno.nome,
                        at.aluno.turma_id or "",
                        at.aluno.turma.nome if at.aluno.turma else "",
                        at.motivo,
                        at.motivo_detalhado or "",
                        at.cid or "",
                        "Sim" if at.saida_imediata else "Não",
                        "Sim" if at.retornara_dia_seguinte else "Não",
                        at.data_retorno_prevista.strftime("%d/%m/%Y") if at.data_retorno_prevista else "",
                        at.observacoes_medicas or "",
                        at.registrado_por_display,
                        timezone.localtime(at.criado_em).strftime("%d/%m/%Y %H:%M:%S") if at.criado_em else "",
                    ])
                return resp

        # 7. USUÁRIOS & EQUIPE ESCOLAR
        elif download == 'usuarios':
            qs = User.objects.order_by('first_name', 'username')
            if fmt == 'json':
                data = [
                    {
                        "id": u.id,
                        "username": u.username,
                        "nome_completo": u.get_full_name(),
                        "email": u.email,
                        "perfil": u.get_role_display(),
                        "telefone": u.telefone or "",
                        "is_staff": u.is_staff,
                        "is_active": u.is_active,
                        "data_cadastro": timezone.localtime(u.date_joined).strftime("%d/%m/%Y %H:%M:%S") if u.date_joined else "",
                    }
                    for u in qs
                ]
                resp = HttpResponse(json.dumps(data, indent=2, ensure_ascii=False), content_type="application/json; charset=utf-8")
                resp['Content-Disposition'] = f'attachment; filename="usuarios_seami_{timestamp}.json"'
                return resp
            else:
                resp = HttpResponse(content_type="text/csv; charset=utf-8-sig")
                resp['Content-Disposition'] = f'attachment; filename="usuarios_seami_{timestamp}.csv"'
                w = csv.writer(resp, delimiter=";")
                w.writerow(["ID", "Usuário", "Nome Completo", "E-mail", "Perfil de Acesso", "Telefone", "É Administrador (Staff)", "Ativo", "Data de Cadastro"])
                for u in qs:
                    w.writerow([
                        u.id,
                        u.username,
                        u.get_full_name(),
                        u.email,
                        u.get_role_display(),
                        u.telefone or "",
                        "Sim" if u.is_staff else "Não",
                        "Sim" if u.is_active else "Não",
                        timezone.localtime(u.date_joined).strftime("%d/%m/%Y %H:%M:%S") if u.date_joined else "",
                    ])
                return resp

    # Dados para renderização do Hub em Ordem Sequencial
    context = {
        'active_tab': 'admin_export',
        'active_module': 'exportacao',
        'total_turmas': Turma.objects.count(),
        'total_alunos': Aluno.objects.count(),
        'total_alunos_ativos': Aluno.objects.filter(ativo=True).count(),
        'total_presencas': RegistroPresenca.objects.count(),
        'total_ocorrencias': OcorrenciaCaderno.objects.exclude(tipo__in=[TipoOcorrencia.AMAMENTACAO, TipoOcorrencia.EXTRACAO]).count(),
        'total_amamentacao': RegistroAmamentacao.objects.count(),
        'total_extracao': RegistroExtracao.objects.count(),
        'total_espaco_materno': RegistroAmamentacao.objects.count() + RegistroExtracao.objects.count(),
        'total_enfermaria': AtendimentoEnfermaria.objects.filter(ativo=True).count(),
        'total_usuarios': User.objects.count(),
        'total_convites': ConviteUsuario.objects.count(),
    }
    return render(request, 'core/central_exportacao.html', context)


import json
import calendar
from datetime import datetime, date, timedelta
# pyrefly: ignore [missing-import]
from django.contrib import messages
from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, HttpResponse
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.db.models import Q, Sum, Count
from .models import (
    Turma, Aluno, RegistroPresenca, StatusPresenca, StatusTurnoPresenca,
    TurnoAluno, LancamentoChamada, DiarioDeClasse, TurnoFiltro,
    TipoOcorrencia, OcorrenciaCaderno, RegistroAmamentacao, RegistroExtracao,
    DiaNaoLetivo, TipoDiaNaoLetivo, Orgao,
    extrair_nome_usuario, obter_responsavel_enfermaria, is_ocorrencia_enfermaria,
    get_dia_nao_letivo, is_dia_nao_letivo
)

MONTH_NAMES_PT = [
    '', 'Janeiro', 'Fevereiro', 'Março', 'Abril', 'Maio', 'Junho',
    'Julho', 'Agosto', 'Setembro', 'Outubro', 'Novembro', 'Dezembro'
]

CORES_SALAS = {
    'alegria': {'bg': '#fef3c7', 'color': '#92400e', 'border': '#fde68a', 'emoji': '💛'},
    'carinho': {'bg': '#fce7f3', 'color': '#9d174d', 'border': '#fbcfe8', 'emoji': '💖'},
    'união': {'bg': '#e0e7ff', 'color': '#3730a3', 'border': '#c7d2fe', 'emoji': '💙'},
    'uniao': {'bg': '#e0e7ff', 'color': '#3730a3', 'border': '#c7d2fe', 'emoji': '💙'},
    'amizade': {'bg': '#dcfce7', 'color': '#166534', 'border': '#bbf7d0', 'emoji': '💚'},
    'felicidade': {'bg': '#f3e8ff', 'color': '#6b21a8', 'border': '#e9d5ff', 'emoji': '💜'},
}

@login_required
def lancar_chamada_view(request):
    """
    Tela de Lançamento de Chamada idêntica ao DailyAttendance do SEAMI,
    incluindo Mini-Calendário Mensal, suporte a 'Todas as salas' e
    filtros por turno (Matutino, Vespertino, Integral).
    """
    today = timezone.localdate()
    
    # Parâmetros da Requisição
    date_str = request.GET.get('date', today.isoformat())
    turma_nome = request.GET.get('classroom', 'all')  # Default 'all' ou sala selecionada
    shift_filter = request.GET.get('shift', 'all')

    try:
        current_date = datetime.strptime(date_str, '%Y-%m-%d').date()
    except ValueError:
        current_date = today

    is_prof = request.user.is_authenticated and getattr(request.user, 'is_professor', False)
    if is_prof:
        turmas = request.user.turmas_como_professor.filter(ativo=True).order_by('nome')
        sem_turma_vinculada = not turmas.exists()
        is_all_classrooms = False
        if sem_turma_vinculada:
            selected_turma = None
        else:
            selected_turma = turmas.filter(Q(nome__iexact=turma_nome) | Q(id=turma_nome if turma_nome.isdigit() else None)).first() or turmas.first()
    else:
        turmas = Turma.objects.filter(ativo=True).order_by('nome')
        sem_turma_vinculada = False
        is_all_classrooms = (turma_nome == 'all' or turma_nome == '' or turma_nome == 'Todas as salas')
        if is_all_classrooms:
            selected_turma = None
        else:
            selected_turma = turmas.filter(Q(nome__iexact=turma_nome) | Q(id=turma_nome if turma_nome.isdigit() else None)).first() or turmas.first()

    # =========================================================================
    # LÓGICA DO CALENDÁRIO MENSAL & DIAS COM CHAMADA LANÇADA
    # =========================================================================
    year = current_date.year
    month = current_date.month
    month_label = f"{MONTH_NAMES_PT[month]} de {year}"

    # Primeiro e último dia do mês exibido
    num_days = calendar.monthrange(year, month)[1]
    first_day_of_month = date(year, month, 1)
    last_day_of_month = date(year, month, num_days)

    # Datas de navegação (mês anterior e próximo)
    prev_month_last_day = first_day_of_month - timedelta(days=1)
    prev_date_str = prev_month_last_day.replace(day=min(current_date.day, prev_month_last_day.day)).isoformat()

    next_month_first_day = last_day_of_month + timedelta(days=1)
    next_num_days = calendar.monthrange(next_month_first_day.year, next_month_first_day.month)[1]
    next_date_str = next_month_first_day.replace(day=min(current_date.day, next_num_days)).isoformat()

    # =========================================================================
    # LÓGICA DO CALENDÁRIO MENSAL & DIAS COM CHAMADA 100% SALVA (SEM PENDÊNCIAS)
    # =========================================================================
    # Carrega alunos ativos no mês para verificar se a chamada foi totalmente concluída
    alunos_ativos_mes_qs = Aluno.objects.filter(ativo=True)\
        .filter(Q(data_entrada__isnull=True) | Q(data_entrada__lte=last_day_of_month))\
        .filter(Q(data_desligamento__isnull=True) | Q(data_desligamento__gte=first_day_of_month))\
        .select_related('turma')
    if is_prof:
        if sem_turma_vinculada:
            alunos_ativos_mes_qs = alunos_ativos_mes_qs.none()
        else:
            alunos_ativos_mes_qs = alunos_ativos_mes_qs.filter(turma__in=turmas)
    alunos_ativos_mes = list(alunos_ativos_mes_qs)

    # Busca todos os registros de presença deste mês agrupados por data
    regs_month_qs = RegistroPresenca.objects.filter(
        data__gte=first_day_of_month,
        data__lte=last_day_of_month
    )
    if is_prof:
        if sem_turma_vinculada:
            regs_month_qs = regs_month_qs.none()
        else:
            regs_month_qs = regs_month_qs.filter(turma__in=turmas)
    regs_month = regs_month_qs.values('data', 'aluno_id', 'turma_id')

    saved_by_date = {}
    for r in regs_month:
        d_k = r['data']
        if d_k not in saved_by_date:
            saved_by_date[d_k] = set()
        saved_by_date[d_k].add(r['aluno_id'])

    # =========================================================================
    # DIAS NÃO LETIVOS / FERIADOS / RECESSOS NO MÊS
    # =========================================================================
    dias_nao_letivos_qs = DiaNaoLetivo.objects.filter(
        data_inicio__lte=last_day_of_month,
        data_fim__gte=first_day_of_month
    )
    if is_prof and not sem_turma_vinculada:
        dias_nao_letivos_qs = dias_nao_letivos_qs.filter(Q(turma__isnull=True) | Q(turma__in=turmas))
    elif selected_turma:
        dias_nao_letivos_qs = dias_nao_letivos_qs.filter(Q(turma__isnull=True) | Q(turma=selected_turma))

    feriados_por_data = {}
    for fer in dias_nao_letivos_qs:
        f_start = max(fer.data_inicio, first_day_of_month)
        f_end = min(fer.data_fim, last_day_of_month)
        curr = f_start
        while curr <= f_end:
            feriados_por_data[curr] = fer
            curr += timedelta(days=1)

    # Monta a grade de dias do calendário
    start_weekday = (first_day_of_month.weekday() + 1) % 7
    calendar_days = []
    
    for p in range(start_weekday):
        calendar_days.append({'is_padding': True})

    for day_num in range(1, num_days + 1):
        d_obj = date(year, month, day_num)
        d_iso = d_obj.isoformat()
        feriado_dia = feriados_por_data.get(d_obj)
        is_feriado_dia = feriado_dia is not None

        # Filtra os alunos matriculados ativos exatamente no dia d_obj
        alunos_no_d_obj = [
            a for a in alunos_ativos_mes
            if (not a.data_entrada or a.data_entrada <= d_obj) and
               (not a.data_desligamento or a.data_desligamento >= d_obj)
        ]

        saved_aluno_ids = saved_by_date.get(d_obj, set())

        if is_feriado_dia:
            # Em dias de feriado/recesso, não há chamada cobrada
            has_attendance = False
        elif selected_turma:
            # Se uma sala específica estiver selecionada, verifica se todos os alunos dela foram salvos
            turma_alunos = [a for a in alunos_no_d_obj if a.turma_id == selected_turma.id]
            total_esperado = len(turma_alunos)
            has_attendance = (
                total_esperado > 0 and 
                len(set(a.id for a in turma_alunos).intersection(saved_aluno_ids)) == total_esperado
            )
        else:
            # Em "Todas as salas", a bolinha verde só aparece quando todas as salas tiverem 100% da chamada concluída
            total_esperado = len(alunos_no_d_obj)
            if total_esperado == 0:
                has_attendance = False
            else:
                all_salas_saved = True
                for t in turmas:
                    t_alunos = [a for a in alunos_no_d_obj if a.turma_id == t.id]
                    if t_alunos:
                        t_salvos = len(set(a.id for a in t_alunos).intersection(saved_aluno_ids))
                        if t_salvos < len(t_alunos):
                            all_salas_saved = False
                            break
                has_attendance = all_salas_saved

        calendar_days.append({
            'is_padding': False,
            'day': day_num,
            'date': d_iso,
            'is_selected': d_obj == current_date,
            'is_today': d_obj == today,
            'is_weekend': d_obj.weekday() in (5, 6),
            'has_attendance': has_attendance,
            'is_feriado': is_feriado_dia,
            'feriado_info': feriado_dia
        })

    # =========================================================================
    # ALUNOS & REGISTROS DA SALA / TODAS AS SALAS E TURNO SELECIONADOS
    # =========================================================================
    cores_salas = {
        'amizade': {'bg': '#f5f3ff', 'color': '#7c3aed', 'border': '#ddd6fe', 'emoji': '🎨'},
        'união': {'bg': '#fffbeb', 'color': '#d97706', 'border': '#fde68a', 'emoji': '🤝'},
        'uniao': {'bg': '#fffbeb', 'color': '#d97706', 'border': '#fde68a', 'emoji': '🤝'},
        'felicidade': {'bg': '#fdf2f8', 'color': '#db2777', 'border': '#fbcfe8', 'emoji': '✨'},
        'carinho': {'bg': '#ecfdf5', 'color': '#059669', 'border': '#a7f3d0', 'emoji': '🧸'},
        'alegria': {'bg': '#eff6ff', 'color': '#2563eb', 'border': '#bfdbfe', 'emoji': '👶'},
    }

    # Alunos matriculados exatamente na data selecionada (respeitando data de entrada e desligamento)
    alunos_no_dia_qs = Aluno.objects.filter(
        Q(data_entrada__isnull=True) | Q(data_entrada__lte=current_date)
    ).filter(
        Q(data_desligamento__isnull=True) | Q(data_desligamento__gte=current_date)
    ).select_related('turma')
    if is_prof:
        if sem_turma_vinculada:
            alunos_no_dia_qs = alunos_no_dia_qs.none()
        else:
            alunos_no_dia_qs = alunos_no_dia_qs.filter(turma__in=turmas)

    alunos_qs = alunos_no_dia_qs
    if selected_turma:
        alunos_qs = alunos_qs.filter(turma=selected_turma)

    if shift_filter != 'all':
        alunos_qs = alunos_qs.filter(turno__iexact=shift_filter)
            
    alunos_qs = alunos_qs.order_by('nome')

    # Verifica se a data atual selecionada é feriado / recesso (indisponibilidade da creche)
    feriado_atual_qs = DiaNaoLetivo.objects.filter(
        data_inicio__lte=current_date,
        data_fim__gte=current_date
    )
    if is_prof and not sem_turma_vinculada:
        feriado_atual_qs = feriado_atual_qs.filter(Q(turma__isnull=True) | Q(turma__in=turmas))
    elif selected_turma:
        feriado_atual_qs = feriado_atual_qs.filter(Q(turma__isnull=True) | Q(turma=selected_turma))
    else:
        feriado_atual_qs = feriado_atual_qs.filter(turma__isnull=True)

    feriado_atual = feriado_atual_qs.first()
    is_feriado_atual = feriado_atual is not None

    # Se a data é feriado/recesso, garante que não existam registros de presença ou ausência na data
    if is_feriado_atual:
        regs_limpar = RegistroPresenca.objects.filter(data=current_date)
        diarios_limpar = DiarioDeClasse.objects.filter(data=current_date)
        if feriado_atual.turma_id:
            regs_limpar = regs_limpar.filter(turma_id=feriado_atual.turma_id)
            diarios_limpar = diarios_limpar.filter(turma_id=feriado_atual.turma_id)
        elif selected_turma:
            regs_limpar = regs_limpar.filter(turma=selected_turma)
            diarios_limpar = diarios_limpar.filter(turma=selected_turma)
        if regs_limpar.exists():
            regs_limpar.delete()
        if diarios_limpar.exists():
            diarios_limpar.delete()

    # Busca Ocorrências do Caderno SEAMI ativas na data
    ocorrencias_data_qs = OcorrenciaCaderno.objects.filter(
        Q(data=current_date, data_fim__isnull=True) |
        Q(data__lte=current_date, data_fim__gte=current_date) |
        Q(data=current_date)
    ).select_related('aluno')

    # Mapeia ocorrência por aluno_id (prioriza faltas e atestados se houver múltiplos registros no dia)
    mapa_ocorrencias = {}
    for oc in ocorrencias_data_qs:
        if oc.aluno_id:
            if oc.aluno_id not in mapa_ocorrencias:
                mapa_ocorrencias[oc.aluno_id] = oc
            elif oc.tipo in [TipoOcorrencia.ATESTADO, TipoOcorrencia.FALTA] and mapa_ocorrencias[oc.aluno_id].tipo not in [TipoOcorrencia.ATESTADO, TipoOcorrencia.FALTA]:
                mapa_ocorrencias[oc.aluno_id] = oc

    # Registros de presença existentes para a data (vazio se for feriado)
    if is_feriado_atual:
        registros = {}
    else:
        regs_query = RegistroPresenca.objects.filter(data=current_date)
        if selected_turma:
            regs_query = regs_query.filter(turma=selected_turma)
        registros = {r.aluno_id: r for r in regs_query}

    students_list = []
    total_presentes = 0
    total_faltas = 0
    total_justificadas = 0

    for aluno in alunos_qs:
        reg = None if is_feriado_atual else registros.get(aluno.id)
        oc_aluno = mapa_ocorrencias.get(aluno.id)

        # Informações de Ocorrência do Caderno SEAMI (Ausência Programada ou Informativo de Atraso/Saída)
        ocorrencia_info = None
        if oc_aluno:
            dt_inicio_str = oc_aluno.data.strftime('%d/%m/%Y')
            dt_fim_str = oc_aluno.data_fim.strftime('%d/%m/%Y') if oc_aluno.data_fim else dt_inicio_str
            periodo_str = f"({dt_inicio_str} a {dt_fim_str})" if (oc_aluno.data_fim and oc_aluno.data_fim != oc_aluno.data) else f"({dt_inicio_str})"
            horario_str = f" às {oc_aluno.horario.strftime('%H:%M')}" if oc_aluno.horario else ""

            if is_feriado_atual:
                # Em dias de feriado, atestados médicos e justificativas/faltas de período em curso
                # não são interrompidos nem excluídos, apenas não geram falta justificada no dia do feriado
                if oc_aluno.tipo == TipoOcorrencia.ATESTADO:
                    ocorrencia_info = {
                        'tipo': oc_aluno.tipo,
                        'is_ausencia': False,
                        'is_atestado': True,
                        'is_falta': False,
                        'is_atraso': False,
                        'is_saida': False,
                        'titulo': f"Atestado Médico Vigente {periodo_str} — Sem falta justificada no feriado",
                        'motivo': oc_aluno.motivo or oc_aluno.observacao or oc_aluno.cid,
                    }
                elif oc_aluno.tipo == TipoOcorrencia.FALTA:
                    titulo_tipo = "Justificativa de Ausência" if oc_aluno.justificado else "Ausência Registrada"
                    ocorrencia_info = {
                        'tipo': oc_aluno.tipo,
                        'is_ausencia': False,
                        'is_atestado': False,
                        'is_falta': True,
                        'is_atraso': False,
                        'is_saida': False,
                        'titulo': f"{titulo_tipo} Vigente {periodo_str} — Sem registro de falta no feriado",
                        'motivo': oc_aluno.motivo or oc_aluno.observacao,
                    }
            elif oc_aluno.tipo == TipoOcorrencia.ATESTADO:
                ocorrencia_info = {
                    'tipo': oc_aluno.tipo,
                    'is_ausencia': True,
                    'is_atestado': True,
                    'is_falta': False,
                    'is_atraso': False,
                    'is_saida': False,
                    'titulo': f"Ausência Programada: Atestado Médico {periodo_str}",
                    'motivo': oc_aluno.motivo or oc_aluno.observacao or oc_aluno.cid,
                }
            elif oc_aluno.tipo == TipoOcorrencia.FALTA:
                titulo_tipo = "Falta Justificada" if oc_aluno.justificado else "Falta Agendada"
                ocorrencia_info = {
                    'tipo': oc_aluno.tipo,
                    'is_ausencia': True,
                    'is_atestado': False,
                    'is_falta': True,
                    'is_atraso': False,
                    'is_saida': False,
                    'titulo': f"Ausência Programada: {titulo_tipo} {periodo_str}",
                    'motivo': oc_aluno.motivo or oc_aluno.observacao,
                }
            elif oc_aluno.tipo == TipoOcorrencia.ATRASO:
                titulo_tipo = "Atraso Justificado" if oc_aluno.justificado else "Atraso"
                ocorrencia_info = {
                    'tipo': oc_aluno.tipo,
                    'is_ausencia': False,
                    'is_atestado': False,
                    'is_falta': False,
                    'is_atraso': True,
                    'is_justificado': oc_aluno.justificado,
                    'is_saida': False,
                    'titulo': f"Registro Informativo: {titulo_tipo}{horario_str}",
                    'motivo': oc_aluno.motivo or oc_aluno.observacao,
                }
            elif oc_aluno.tipo == TipoOcorrencia.SAIDA:
                titulo_tipo = "Saída Antecipada (com retorno)" if oc_aluno.retorna else "Saída Antecipada"
                ocorrencia_info = {
                    'tipo': oc_aluno.tipo,
                    'is_ausencia': False,
                    'is_atestado': False,
                    'is_falta': False,
                    'is_atraso': False,
                    'is_saida': True,
                    'is_retorna': oc_aluno.retorna,
                    'titulo': f"Registro Informativo: {titulo_tipo}{horario_str}",
                    'motivo': oc_aluno.motivo or oc_aluno.observacao,
                }

        # Status prévio ou valor default (em feriados, nenhuma criança possui registro de presença ou ausência)
        status_matutino = reg.status_matutino if reg else None
        status_vespertino = reg.status_vespertino if reg else None
        observacao = reg.observacao if reg else ''

        # Verifica se o aluno já tem presença salva de acordo com o turno do aluno
        aluno_shift = (aluno.turno or 'integral').lower()
        is_saved = False
        is_pendente = False

        if not is_feriado_atual and reg:
            if aluno_shift == 'matutino':
                is_saved = reg.status_matutino in [StatusTurnoPresenca.PRESENTE, StatusTurnoPresenca.AUSENTE, StatusTurnoPresenca.JUSTIFICADO]
            elif aluno_shift == 'vespertino':
                is_saved = reg.status_vespertino in [StatusTurnoPresenca.PRESENTE, StatusTurnoPresenca.AUSENTE, StatusTurnoPresenca.JUSTIFICADO]
            else: # integral
                is_saved = (
                    reg.status_matutino in [StatusTurnoPresenca.PRESENTE, StatusTurnoPresenca.AUSENTE, StatusTurnoPresenca.JUSTIFICADO] and
                    reg.status_vespertino in [StatusTurnoPresenca.PRESENTE, StatusTurnoPresenca.AUSENTE, StatusTurnoPresenca.JUSTIFICADO]
                )
        
        is_pendente = (not is_saved) and (not is_feriado_atual)

        # Status geral da linha (usado para resumo; vazio em feriados)
        if is_feriado_atual:
            status_geral = ''
        else:
            status_geral = reg.status if reg else StatusPresenca.PRESENTE
            if reg and is_saved:
                if status_geral in [StatusPresenca.PRESENTE, StatusPresenca.PARCIAL]:
                    total_presentes += 1
                elif status_geral == StatusPresenca.AUSENTE:
                    total_faltas += 1
                elif status_geral == StatusPresenca.JUSTIFICADO:
                    total_justificadas += 1

        turma_aluno = aluno.turma
        turma_nome_str = turma_aluno.nome if turma_aluno else ''
        turma_style = cores_salas.get(turma_nome_str.lower().strip(), {'bg': '#f1f5f9', 'color': '#475569', 'border': '#cbd5e1', 'emoji': '🏫'})

        motivo_pend = ''
        if is_pendente:
            if aluno_shift == 'matutino':
                motivo_pend = 'Pendente Matutino'
            elif aluno_shift == 'vespertino':
                motivo_pend = 'Pendente Vespertino'
            else:
                mat_pend = status_matutino not in [StatusTurnoPresenca.PRESENTE, StatusTurnoPresenca.AUSENTE, StatusTurnoPresenca.JUSTIFICADO]
                vesp_pend = status_vespertino not in [StatusTurnoPresenca.PRESENTE, StatusTurnoPresenca.AUSENTE, StatusTurnoPresenca.JUSTIFICADO]
                if mat_pend and vesp_pend:
                    motivo_pend = 'Pendente Geral'
                elif mat_pend:
                    motivo_pend = 'Pendente Matutino'
                elif vesp_pend:
                    motivo_pend = 'Pendente Vespertino'
                else:
                    motivo_pend = 'Pendente'

        students_list.append({
            'aluno': aluno,
            'registro': reg,
            'id': aluno.id,
            'nome': aluno.nome,
            'turma_nome': turma_nome_str,
            'turma_style': turma_style,
            'turno': (aluno.turno or 'Integral').capitalize(),
            'status': status_geral,
            'status_matutino': status_matutino,
            'status_vespertino': status_vespertino,
            'status_geral': status_geral,
            'observacao': observacao,
            'obs': observacao,
            'has_acompanhamento': getattr(aluno, 'has_acompanhamento', False),
            'acompanhamento_obs': getattr(aluno, 'acompanhamento_obs', ''),
            'acompanhamento_dias': getattr(aluno, 'acompanhamento_dias', ''),
            'ausencia_programada': ocorrencia_info,
            'ocorrencia_info': ocorrencia_info,
            'motivo_pendencia': motivo_pend,
            'is_saved': is_saved,
            'is_pendente': is_pendente,
        })

    # Status por turno para as bolinhas indicadoras
    def get_shift_saved_status(shift_name):
        shift_students = [s for s in students_list if s['aluno'].turno == shift_name or s['aluno'].turno == 'integral']
        if not shift_students:
            return {'has_students': False, 'is_saved': False}
        all_saved = all(s['is_saved'] for s in shift_students)
        return {'has_students': True, 'is_saved': all_saved}

    shifts_saved_status = {
        'matutino': get_shift_saved_status('matutino'),
        'vespertino': get_shift_saved_status('vespertino'),
        'integral': get_shift_saved_status('integral'),
    }

    # Status geral de chamada por sala na data selecionada
    all_saved_in_date_ids = set(RegistroPresenca.objects.filter(
        data=current_date,
        aluno_id__in=alunos_no_dia_qs.values_list('id', flat=True)
    ).values_list('aluno_id', flat=True))

    total_salas_count = turmas.count()
    salas_status_list = []
    for t in turmas:
        t_alunos_ids = set(alunos_no_dia_qs.filter(turma=t).values_list('id', flat=True))
        t_salvos = len(t_alunos_ids.intersection(all_saved_in_date_ids))
        t_is_saved = (len(t_alunos_ids) > 0 and t_salvos == len(t_alunos_ids))
        salas_status_list.append({
            'turma': t,
            'is_saved': t_is_saved,
            'total_alunos': len(t_alunos_ids),
            'total_salvos': t_salvos,
            'turma_style': CORES_SALAS.get(t.nome.lower().strip(), {'bg': '#f1f5f9', 'color': '#475569', 'border': '#cbd5e1', 'emoji': '🏫'})
        })

    salas_lancadas_count = sum(1 for s in salas_status_list if s['is_saved'])

    if selected_turma:
        is_attendance_saved = next((s['is_saved'] for s in salas_status_list if s['turma'].id == selected_turma.id), False)
    else:
        is_attendance_saved = (salas_lancadas_count == total_salas_count and total_salas_count > 0)

    total_alunos = len(students_list)
    taxa_presenca = 0 if is_feriado_atual else (round((total_presentes / total_alunos) * 100) if total_alunos > 0 else 100)

    if is_feriado_atual:
        # Se o dia é feriado/recesso, não há pendências de chamada
        alunos_pendentes_dia = []
        total_pendentes_dia = 0
        salas_pendentes_dia = []
        is_attendance_saved = True
    else:
        alunos_pendentes_dia = [s for s in students_list if s['is_pendente']]
        total_pendentes_dia = len(alunos_pendentes_dia)
        salas_pendentes_dia = [s for s in salas_status_list if not s['is_saved']]

    context = {
        'is_professor': is_prof,
        'sem_turma_vinculada': sem_turma_vinculada,
        'turmas': turmas,
        'selected_turma': selected_turma,
        'is_all_classrooms': is_all_classrooms,
        'current_classroom_param': 'all' if is_all_classrooms else (selected_turma.nome if selected_turma else ''),
        'attendance_date': current_date.isoformat(),
        'attendance_date_formatted': current_date.strftime('%d/%m/%Y'),
        'month_label': month_label,
        'prev_date_str': prev_date_str,
        'next_date_str': next_date_str,
        'calendar_days': calendar_days,
        'shift_filter': shift_filter,
        'students_list': students_list,
        'total_alunos': total_alunos,
        'total_presentes': total_presentes,
        'total_faltas': total_faltas,
        'total_justificadas': total_justificadas,
        'taxa_presenca': taxa_presenca,
        'shifts_saved_status': shifts_saved_status,
        'is_attendance_saved': is_attendance_saved,
        'salas_lancadas_count': salas_lancadas_count,
        'total_salas_count': total_salas_count,
        'salas_status_list': salas_status_list,
        'alunos_pendentes_dia': alunos_pendentes_dia,
        'total_pendentes_dia': total_pendentes_dia,
        'salas_pendentes_dia': salas_pendentes_dia,
        'feriado_atual': feriado_atual,
        'is_feriado_atual': is_feriado_atual,
        'tipos_dias_nao_letivos': TipoDiaNaoLetivo.choices,
        'active_tab': 'attendance',
        'active_module': 'lancamento',
    }
    return render(request, 'presencas/lancar_chamada.html', context)


@login_required
@require_POST
def salvar_chamada_lote_view(request):
    """
    Salva a sessão de Diário de Classe e atualiza os Registros de Presença
    de forma 100% relacional e atômica no PostgreSQL.
    """
    try:
        data = json.loads(request.body)
        turma_id = data.get('turma_id')
        data_chamada_str = data.get('date')
        shift = data.get('shift', 'all')
        items = data.get('items', [])
        obs_geral = data.get('obs_geral', '')

        if not data_chamada_str:
            return JsonResponse({'success': False, 'error': 'Data obrigatória'}, status=400)

        data_chamada = datetime.strptime(data_chamada_str, '%Y-%m-%d').date()

        # Bloqueia lançamento de chamada em feriado / dia de indisponibilidade de funcionamento da creche
        feriado_bloqueio = get_dia_nao_letivo(
            data_chamada,
            turma=int(turma_id) if (turma_id and str(turma_id).isdigit()) else None
        )
        if feriado_bloqueio:
            return JsonResponse({
                'success': False,
                'error': (
                    f'Indisponibilidade de funcionamento da creche: {data_chamada.strftime("%d/%m/%Y")} '
                    f'está classificado como {feriado_bloqueio.get_tipo_display()} ({feriado_bloqueio.descricao}). '
                    f'Os feriados não devem ter registros de presença ou ausência de nenhuma criança.'
                )
            }, status=400)

        from django.db import transaction
        with transaction.atomic():
            salvos = 0
            for item in items:
                aluno_id = item.get('student_id')
                # Status original enviado pelo professor na chamada
                status_chamada_raw = item.get('status', StatusPresenca.PRESENTE)
                status = status_chamada_raw
                obs = item.get('obs', '')

                aluno = Aluno.objects.filter(id=aluno_id).select_related('turma').first()
                if not aluno:
                    continue

                aluno_turma = aluno.turma

                # Se a turma específica do aluno estiver em feriado/recesso nesta data, ignora e limpa qualquer registro
                if is_dia_nao_letivo(data_chamada, turma=aluno_turma):
                    RegistroPresenca.objects.filter(aluno=aluno, data=data_chamada).delete()
                    continue

                # Restrição de segurança: Professor só pode salvar chamada para suas turmas vinculadas
                if request.user.is_authenticated and getattr(request.user, 'is_professor', False):
                    prof_turmas_ids = set(request.user.turmas_como_professor.values_list('id', flat=True))
                    if not aluno_turma or aluno_turma.id not in prof_turmas_ids:
                        return JsonResponse({
                            'success': False,
                            'error': f'Permissão negada: você não é professor vinculado à sala de {aluno.nome}.'
                        }, status=403)

                nome_usuario_atual = extrair_nome_usuario(request.user)

                # Obtém ou cria a sessão de Diário de Classe para a turma daquele aluno
                diario, _ = DiarioDeClasse.objects.get_or_create(
                    turma=aluno_turma,
                    data=data_chamada,
                    turno=shift,
                    defaults={
                        'registrado_por': request.user,
                        'registrado_por_nome': nome_usuario_atual,
                        'observacao': obs_geral
                    }
                )

                reg, _ = RegistroPresenca.objects.get_or_create(
                    aluno=aluno,
                    data=data_chamada,
                    defaults={
                        'diario_classe': diario,
                        'turma': aluno_turma,
                        'registrado_por': request.user,
                        'registrado_por_nome': nome_usuario_atual,
                        'status_chamada': status_chamada_raw
                    }
                )

                reg.diario_classe = diario
                reg.turma = aluno_turma
                reg.registrado_por = request.user
                reg.registrado_por_nome = nome_usuario_atual
                # Busca se há ocorrência prévia ativa no Caderno SEAMI para esta data
                ocorr_justificada = OcorrenciaCaderno.objects.filter(
                    aluno=aluno,
                    tipo__in=[TipoOcorrencia.FALTA, TipoOcorrencia.ATESTADO]
                ).filter(
                    Q(data=data_chamada) | (Q(data__lte=data_chamada) & Q(data_fim__gte=data_chamada))
                ).filter(
                    Q(justificado=True) | Q(tipo=TipoOcorrencia.ATESTADO)
                ).first()

                # Se a falta justificada teve origem na Enfermaria, preserva o responsável da Enfermaria (role Enfermeira)
                if ocorr_justificada and is_ocorrencia_enfermaria(ocorr_justificada):
                    reg.registrado_por, reg.registrado_por_nome = obter_responsavel_enfermaria(
                        ocorr_justificada.registrado_por,
                        ocorr_justificada.registrado_por_nome
                    )

                # Se na chamada o status for JUSTIFICADO, garante que exista registro no Caderno SEAMI
                # SOMENTE se ainda NÃO houver ocorrência (falta ou atestado) cobrindo esta data
                if status_chamada_raw == StatusPresenca.JUSTIFICADO:
                    if not ocorr_justificada:
                        OcorrenciaCaderno.objects.create(
                            aluno=aluno,
                            turma=aluno_turma,
                            data=data_chamada,
                            data_fim=data_chamada,
                            tipo=TipoOcorrencia.FALTA,
                            justificado=True,
                            motivo=obs or '',
                            registrado_por=request.user,
                            registrado_por_nome=nome_usuario_atual
                        )
                    else:
                        if not obs and ocorr_justificada.motivo:
                            obs = ocorr_justificada.motivo
                    status = StatusPresenca.JUSTIFICADO
                elif status_chamada_raw == StatusPresenca.AUSENTE:
                    if ocorr_justificada:
                        status = StatusPresenca.JUSTIFICADO
                        if not obs and ocorr_justificada.motivo:
                            obs = ocorr_justificada.motivo
                elif status_chamada_raw == StatusPresenca.PRESENTE:
                    # Se há justificativa/atestado ativo legalmente registrado no Caderno SEAMI, preserva o status Justificado
                    if ocorr_justificada:
                        status = StatusPresenca.JUSTIFICADO
                        if not obs and ocorr_justificada.motivo:
                            obs = ocorr_justificada.motivo

                turno_aluno = (aluno.turno or 'integral').lower()

                # Atualiza os status conforme o turno em que a chamada foi realizada
                if shift == 'matutino':
                    reg.status_matutino = status
                    if turno_aluno == 'matutino':
                        reg.status_vespertino = StatusTurnoPresenca.NA
                    elif not reg.status_vespertino:
                        reg.status_vespertino = StatusTurnoPresenca.PENDENTE
                elif shift == 'vespertino':
                    reg.status_vespertino = status
                    if turno_aluno == 'vespertino':
                        reg.status_matutino = StatusTurnoPresenca.NA
                    elif not reg.status_matutino:
                        reg.status_matutino = StatusTurnoPresenca.PENDENTE
                else:  # all / integral
                    if turno_aluno == 'matutino':
                        reg.status_matutino = status
                        reg.status_vespertino = StatusTurnoPresenca.NA
                    elif turno_aluno == 'vespertino':
                        reg.status_matutino = StatusTurnoPresenca.NA
                        reg.status_vespertino = status
                    else:  # integral
                        reg.status_matutino = status
                        reg.status_vespertino = status

                reg.calcular_status_e_observacao(custom_obs=obs)
                reg.save()
                salvos += 1

        msg_sucesso = f'Chamada lançada com sucesso! ({salvos} criança(s) registrada(s))'
        messages.success(request, msg_sucesso)

        return JsonResponse({
            'success': True,
            'message': msg_sucesso,
            'saved_count': salvos
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_POST
def salvar_feriado_recesso_view(request):
    """
    Cadastra ou edita um Dia Não Letivo / Feriado / Recesso (incluindo intervalos prolongados).
    Nesses dias, a chamada é dispensada e qualquer registro prévio de presença,
    falta, justificativa ou atraso existente na data é anulado (deletado).
    Possui camada de confirmação para informar e exigir confirmação explícita do gestor
    caso já existam registros lançados no período.
    """
    try:
        data = json.loads(request.body)
        feriado_id = data.get('feriado_id')
        data_inicio_str = data.get('data_inicio')
        data_fim_str = data.get('data_fim') or data_inicio_str
        tipo = data.get('tipo', TipoDiaNaoLetivo.FERIADO)
        descricao = data.get('descricao', '').strip()
        turma_id = data.get('turma_id')
        confirmar_exclusao = data.get('confirmar_exclusao', False)

        if not data_inicio_str or not descricao:
            return JsonResponse({'success': False, 'error': 'Data inicial e descrição/motivo são obrigatórios.'}, status=400)

        data_inicio = datetime.strptime(data_inicio_str, '%Y-%m-%d').date()
        data_fim = datetime.strptime(data_fim_str, '%Y-%m-%d').date()

        if data_fim < data_inicio:
            return JsonResponse({'success': False, 'error': 'A data de término não pode ser anterior à data de início.'}, status=400)

        turma_obj = None
        if turma_id and str(turma_id).strip() and str(turma_id) != 'all':
            if str(turma_id).isdigit():
                turma_obj = Turma.objects.filter(id=int(turma_id)).first()
            else:
                turma_obj = Turma.objects.filter(nome__iexact=str(turma_id).strip()).first()

        # Localiza registros prévios do(s) dia(s) do feriado que serão removidos na chamada.
        # IMPORTANTE: Justificativas de falta e Atestados Médicos ( especialmente lançamentos de múltiplos dias,
        # ex: 5 dias onde o 4º dia é feriado) NUNCA devem ter o registro do Caderno SEAMI excluído!
        # Somente o RegistroPresenca do dia específico do feriado é removido, mantendo todos os outros dias intactos.
        regs_qs = RegistroPresenca.objects.filter(data__gte=data_inicio, data__lte=data_fim)
        diarios_qs = DiarioDeClasse.objects.filter(data__gte=data_inicio, data__lte=data_fim)
        ocorrs_qs = OcorrenciaCaderno.objects.filter(
            tipo__in=[TipoOcorrencia.ATRASO, TipoOcorrencia.SAIDA],
            data__gte=data_inicio,
            data__lte=data_fim
        )
        if turma_obj:
            regs_qs = regs_qs.filter(turma=turma_obj)
            diarios_qs = diarios_qs.filter(turma=turma_obj)
            ocorrs_qs = ocorrs_qs.filter(Q(turma=turma_obj) | Q(aluno__turma=turma_obj))

        count_presencas = regs_qs.count()
        count_diarios = diarios_qs.count()
        count_ocorrencias = ocorrs_qs.count()
        total_afetados = count_presencas + count_diarios + count_ocorrencias

        # CAMADA DE CONFIRMAÇÃO:
        # Se existem registros no período e o gestor ainda não confirmou explicitamente a anulação
        if total_afetados > 0 and not confirmar_exclusao:
            tipo_label = dict(TipoDiaNaoLetivo.choices).get(tipo, 'Feriado / Recesso')
            periodo_txt = f"{data_inicio.strftime('%d/%m/%Y')} a {data_fim.strftime('%d/%m/%Y')}" if data_inicio != data_fim else data_inicio.strftime('%d/%m/%Y')
            return JsonResponse({
                'success': False,
                'requires_confirmation': True,
                'total_afetados': total_afetados,
                'count_presencas': count_presencas,
                'count_ocorrencias': count_ocorrencias,
                'count_diarios': count_diarios,
                'tipo_nome': tipo_label,
                'periodo': periodo_txt,
                'message': (
                    f'Existem {total_afetados} registro(s) realizados exatamente na data deste feriado '
                    f'({count_presencas} presença(s)/ausência(s) na chamada, {count_ocorrencias} atraso(s)/saída(s) '
                    f'e {count_diarios} diário(s) de classe). Ao confirmar este dia como {tipo_label} (indisponibilidade da creche), '
                    f'somente os registros do dia do feriado ({periodo_txt}) serão removidos. '
                    f'Justificativas e atestados médicos de múltiplos dias não serão excluídos, permanecendo ativos nos demais dias do período.'
                )
            })

        from django.db import transaction
        with transaction.atomic():
            if feriado_id and str(feriado_id).isdigit():
                feriado = DiaNaoLetivo.objects.filter(id=int(feriado_id)).first()
                if not feriado:
                    return JsonResponse({'success': False, 'error': 'Registro de feriado/recesso não encontrado.'}, status=404)
                feriado.data_inicio = data_inicio
                feriado.data_fim = data_fim
                feriado.tipo = tipo
                feriado.descricao = descricao
                feriado.turma = turma_obj
                feriado.save()
            else:
                feriado = DiaNaoLetivo.objects.create(
                    data_inicio=data_inicio,
                    data_fim=data_fim,
                    tipo=tipo,
                    descricao=descricao,
                    turma=turma_obj,
                    registrado_por=request.user
                )

            # Remove apenas os registros de presença, diários e atrasos/saídas pontuais do dia do feriado
            regs_qs.delete()
            diarios_qs.delete()
            ocorrs_qs.delete()

        msg = f'{feriado.get_tipo_display()} "{feriado.descricao}" registrado com sucesso para o período {feriado.periodo_formatado}!'
        if total_afetados > 0:
            msg += f' ({total_afetados} registro(s) prévios de presenças/justificativas/atrasos foram anulados).'

        messages.success(request, msg)

        return JsonResponse({
            'success': True,
            'message': msg,
            'feriado_id': feriado.id,
            'registros_anulados': total_afetados
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
@require_POST
def excluir_feriado_recesso_view(request):
    """
    Remove o Dia Não Letivo / Feriado / Recesso, restaurando os dias como dias letivos normais.
    """
    try:
        data = json.loads(request.body)
        feriado_id = data.get('feriado_id')
        if not feriado_id:
            return JsonResponse({'success': False, 'error': 'ID do feriado é obrigatório.'}, status=400)

        feriado = DiaNaoLetivo.objects.filter(id=int(feriado_id)).first()
        if not feriado:
            return JsonResponse({'success': False, 'error': 'Registro de feriado/recesso não encontrado.'}, status=404)

        desc = feriado.descricao
        periodo = feriado.periodo_formatado
        feriado.delete()

        msg_del = f'Feriado/Recesso "{desc}" ({periodo}) excluído com sucesso. Os dias voltaram a ser dias letivos normais.'
        messages.success(request, msg_del)

        return JsonResponse({
            'success': True,
            'message': msg_del
        })
    except Exception as e:
        return JsonResponse({'success': False, 'error': str(e)}, status=500)


@login_required
def consulta_chamada_view(request):
    """
    Tela de Registros e Exportação & Relatórios de Frequência do Módulo I:
    Abas:
    1. 'consulta' -> Registros e Exportação (Histórico de Presenças com filtros)
    2. 'relatorios' -> Relatórios & Situação do Aluno (Frequência Diária Geral, Semanal/Mensal e Situação Individual)
    """
    today = timezone.localdate()
    frequency_tab = request.GET.get('tab', 'consulta')  # 'consulta' | 'relatorios'

    is_prof = request.user.is_authenticated and getattr(request.user, 'is_professor', False)
    if is_prof:
        turmas = request.user.turmas_como_professor.filter(ativo=True).order_by('nome')
        alunos_todos = Aluno.objects.filter(ativo=True, turma__in=turmas).select_related('turma').order_by('nome')
    else:
        turmas = Turma.objects.filter(ativo=True).order_by('nome')
        alunos_todos = Aluno.objects.filter(ativo=True).select_related('turma').order_by('nome')

    # Dados da aba 1: Consulta / Histórico de Presenças
    filter_type = request.GET.get('filter_type')
    if not filter_type:
        if 'date_start' in request.GET or 'date_end' in request.GET:
            filter_type = 'custom'
        else:
            filter_type = 'month'

    month_ref = request.GET.get('month_ref', f"{today.year}-{today.month:02d}")
    turma_id = request.GET.get('classroom', '').strip()
    status_filter = request.GET.get('status', '').strip()
    search_query = request.GET.get('q', '').strip()
    student_id_param = request.GET.get('student_id', '').strip()

    if filter_type == 'custom':
        date_start_str = request.GET.get('date_start', (today.replace(day=1)).isoformat())
        date_end_str = request.GET.get('date_end', today.isoformat())
        try:
            start_date = datetime.strptime(date_start_str, '%Y-%m-%d').date()
        except ValueError:
            start_date = today.replace(day=1)
        try:
            end_date = datetime.strptime(date_end_str, '%Y-%m-%d').date()
        except ValueError:
            end_date = today
    else:
        try:
            y, m = map(int, month_ref.split('-'))
            start_date = date(y, m, 1)
            num_days = calendar.monthrange(y, m)[1]
            end_date = date(y, m, num_days)
        except Exception:
            start_date = today.replace(day=1)
            end_date = today
            month_ref = f"{today.year}-{today.month:02d}"
        date_start_str = start_date.isoformat()
        date_end_str = end_date.isoformat()

    registros = RegistroPresenca.objects.filter(
        data__gte=start_date,
        data__lte=end_date
    ).select_related('aluno', 'turma', 'registrado_por')

    if is_prof:
        registros = registros.filter(turma__in=turmas)

    if turma_id:
        if turma_id.isdigit():
            registros = registros.filter(Q(turma_id=int(turma_id)) | Q(turma__nome__iexact=turma_id))
        else:
            clean_turma = turma_id.replace('Sala ', '').strip()
            registros = registros.filter(Q(turma__nome__iexact=turma_id) | Q(turma__nome__iexact=clean_turma))

    if status_filter:
        registros = registros.filter(status=status_filter)

    if student_id_param and student_id_param.isdigit():
        registros = registros.filter(aluno_id=int(student_id_param))

    if search_query:
        registros = registros.filter(
            Q(aluno__nome__icontains=search_query) |
            Q(turma__nome__icontains=search_query) |
            Q(observacao__icontains=search_query)
        )

    registros = registros.order_by('-data', 'aluno__nome')

    # Dados da aba 2: Relatórios & Situação do Aluno (Frequência Diária Geral)
    report_daily_date_str = request.GET.get('daily_date', today.isoformat())
    try:
        report_daily_date = datetime.strptime(report_daily_date_str, '%Y-%m-%d').date()
    except ValueError:
        report_daily_date = today

    daily_regs = RegistroPresenca.objects.filter(data=report_daily_date)
    if is_prof:
        daily_regs = daily_regs.filter(turma__in=turmas)
    daily_present = daily_regs.filter(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL]).count()
    daily_lack = daily_regs.filter(status=StatusPresenca.AUSENTE).count()
    daily_justified = daily_regs.filter(status=StatusPresenca.JUSTIFICADO).count()
    daily_total = daily_present + daily_lack + daily_justified
    daily_rate = round((daily_present / daily_total) * 100) if daily_total > 0 else 0

    daily_stats = {
        'date': report_daily_date,
        'date_str': report_daily_date.isoformat(),
        'present': daily_present,
        'lack': daily_lack,
        'justified': daily_justified,
        'total': daily_total,
        'rate': daily_rate,
        'has_data': daily_total > 0
    }

    # 2. Relatório Semanal e Mensal (com suporte a filtro por sala, apenas dias úteis)
    weekly_room = request.GET.get('weekly_room', 'all')
    weekly_regs_scope = RegistroPresenca.objects.filter(
        data__week_day__in=[2, 3, 4, 5, 6]
    ).filter(
        Q(data__lte=today) | Q(diario_classe__isnull=False) | Q(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL])
    )
    if is_prof:
        weekly_regs_scope = weekly_regs_scope.filter(turma__in=turmas)
    if weekly_room != 'all' and weekly_room:
        w_clean = str(weekly_room).replace('Sala', '').replace('sala', '').strip()
        weekly_regs_scope = weekly_regs_scope.filter(
            Q(turma_id=weekly_room if str(weekly_room).isdigit() else None) |
            Q(turma__nome__iexact=weekly_room) |
            Q(turma__nome__iexact=w_clean)
        )

    # Semanas (últimas 8 semanas a partir da segunda-feira atual)
    weekly_stats_list = []
    curr_weekday = today.weekday()  # 0 = Segunda
    curr_monday = today - timedelta(days=curr_weekday)

    for w_idx in range(8):
        w_start = curr_monday - timedelta(weeks=w_idx)
        w_end = w_start + timedelta(days=4)  # Segunda a Sexta
        w_regs = weekly_regs_scope.filter(data__gte=w_start, data__lte=w_end)
        datas_efetivas_w = set(
            w_regs.filter(
                Q(diario_classe__isnull=False) | Q(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL])
            ).values_list('data', flat=True)
        )
        if datas_efetivas_w:
            w_regs = w_regs.filter(data__in=datas_efetivas_w)
        w_pres = w_regs.filter(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL]).count()
        w_falt = w_regs.filter(status__in=[StatusPresenca.AUSENTE, StatusPresenca.JUSTIFICADO]).count()
        w_tot = w_pres + w_falt
        if w_tot > 0:
            w_rate = round((w_pres / w_tot) * 100)
            weekly_stats_list.append({
                'week': f"{w_start.strftime('%d/%m')} a {w_end.strftime('%d/%m/%Y')}",
                'present': w_pres,
                'total': w_tot,
                'rate': w_rate
            })

    # Relatório Mensal consolidado
    monthly_stats_list = []
    for i in range(7, -1, -1):
        target_m = today.month - i
        target_y = today.year
        while target_m <= 0:
            target_m += 12
            target_y -= 1
        m_start = date(target_y, target_m, 1)
        m_days = calendar.monthrange(target_y, target_m)[1]
        m_end = date(target_y, target_m, m_days)
        m_regs = weekly_regs_scope.filter(data__gte=m_start, data__lte=m_end)
        datas_efetivas_m = set(
            m_regs.filter(
                Q(diario_classe__isnull=False) | Q(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL])
            ).values_list('data', flat=True)
        )
        if datas_efetivas_m:
            m_regs = m_regs.filter(data__in=datas_efetivas_m)
        m_pres = m_regs.filter(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL]).count()
        m_falt = m_regs.filter(status__in=[StatusPresenca.AUSENTE, StatusPresenca.JUSTIFICADO]).count()
        m_tot = m_pres + m_falt
        if m_tot > 0:
            m_rate = round((m_pres / m_tot) * 100)
            monthly_stats_list.append({
                'month': f"{MONTH_NAMES_PT[target_m]} / {target_y}",
                'present': m_pres,
                'total': m_tot,
                'rate': m_rate
            })

    # Situação Individual do Aluno Selecionado
    selected_student_id = request.GET.get('student_id')
    individual_stats = None
    if selected_student_id:
        student_obj = Aluno.objects.filter(id=selected_student_id).select_related('turma').first()
        if student_obj:
            std_regs = RegistroPresenca.objects.filter(
                aluno=student_obj,
                data__week_day__in=[2, 3, 4, 5, 6]
            ).filter(
                Q(data__lte=today) | Q(diario_classe__isnull=False) | Q(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL])
            )
            std_pres = std_regs.filter(status__in=[StatusPresenca.PRESENTE, StatusPresenca.PARCIAL]).count()
            std_lack = std_regs.filter(status=StatusPresenca.AUSENTE).count()
            std_just = std_regs.filter(status=StatusPresenca.JUSTIFICADO).count()
            std_tot = std_pres + std_lack + std_just
            std_rate = round((std_pres / std_tot) * 100) if std_tot > 0 else 100
            individual_stats = {
                'aluno': student_obj,
                'present': std_pres,
                'lack': std_lack,
                'justified': std_just,
                'total': std_tot,
                'rate': std_rate
            }

    context = {
        'frequency_tab': frequency_tab,
        'registros': registros[:300],
        'total_registros': registros.count(),
        'turmas': turmas,
        'alunos_todos': alunos_todos,
        'filter_type': filter_type,
        'month_ref': month_ref,
        'date_start': start_date.isoformat(),
        'date_end': end_date.isoformat(),
        'selected_classroom': int(turma_id) if turma_id.isdigit() else turma_id,
        'selected_status': status_filter,
        'search_query': search_query,
        'daily_stats': daily_stats,
        'weekly_stats_list': weekly_stats_list,
        'weekly_room': weekly_room,
        'monthly_stats_list': monthly_stats_list,
        'individual_stats': individual_stats,
        'selected_student_id': int(selected_student_id) if selected_student_id and selected_student_id.isdigit() else (int(student_id_param) if student_id_param and student_id_param.isdigit() else None),
        'student_id': student_id_param,
        'active_tab': 'attendance',
        'active_module': 'relatorios' if frequency_tab == 'relatorios' else 'consulta',
    }
    return render(request, 'presencas/consulta_chamada.html', context)


def _salvar_historico_manual_aluno(aluno, historico_json_str, sync_aluno_atual=False):
    """
    Salva manualmente a lista de períodos de movimentação do aluno por Turma (Sala) e Turno.
    Se sync_aluno_atual=True, sincroniza a turma e o turno atuais do aluno com o último período.
    """
    from .models import HistoricoAlocacaoAluno
    if not aluno or not historico_json_str:
        return

    try:
        items = json.loads(historico_json_str)
    except Exception:
        return

    if not isinstance(items, list):
        return

    turmas_dict = {t.id: t for t in Turma.objects.all()}
    keep_ids = []
    registros_processados = []

    for row in items:
        if not isinstance(row, dict):
            continue
        t_id_raw = str(row.get('turma_id') or '').strip()
        turma_obj = turmas_dict.get(int(t_id_raw)) if t_id_raw.isdigit() else None
        if not turma_obj:
            turma_obj = aluno.turma
        t_nome = turma_obj.nome if turma_obj else (row.get('turma_nome') or '')

        turno_val = str(row.get('turno') or aluno.turno or 'integral').strip().lower()
        if turno_val not in ['integral', 'matutino', 'vespertino']:
            turno_val = 'integral'

        dt_ini_str = str(row.get('data_inicio') or '').strip()
        dt_fim_str = str(row.get('data_fim') or '').strip()
        obs_val = str(row.get('observacao') or '').strip()

        dt_ini = None
        if dt_ini_str:
            try:
                dt_ini = datetime.strptime(dt_ini_str, '%Y-%m-%d').date()
            except ValueError:
                dt_ini = None

        dt_fim = None
        if dt_fim_str:
            try:
                dt_fim = datetime.strptime(dt_fim_str, '%Y-%m-%d').date()
            except ValueError:
                dt_fim = None

        row_id = str(row.get('id') or '').strip()
        reg_obj = None
        if row_id.isdigit():
            reg_obj = HistoricoAlocacaoAluno.objects.filter(id=int(row_id), aluno=aluno).first()

        if reg_obj:
            reg_obj.turma = turma_obj
            reg_obj.turma_nome = t_nome
            reg_obj.turno = turno_val
            reg_obj.data_inicio = dt_ini
            reg_obj.data_fim = dt_fim
            reg_obj.observacao = obs_val
            reg_obj.save()
        else:
            reg_obj = HistoricoAlocacaoAluno.objects.create(
                aluno=aluno,
                turma=turma_obj,
                turma_nome=t_nome,
                turno=turno_val,
                data_inicio=dt_ini,
                data_fim=dt_fim,
                observacao=obs_val
            )
        keep_ids.append(reg_obj.id)
        registros_processados.append(reg_obj)

    if keep_ids:
        HistoricoAlocacaoAluno.objects.filter(aluno=aluno).exclude(id__in=keep_ids).delete()
        if sync_aluno_atual and registros_processados:
            ordenados = sorted(
                registros_processados,
                key=lambda r: (r.data_inicio.isoformat() if r.data_inicio else '0000-00-00', r.id or 0)
            )
            ultimo = ordenados[-1]
            mudou = False
            if ultimo.turma_id and aluno.turma_id != ultimo.turma_id:
                aluno.turma_id = ultimo.turma_id
                mudou = True
            if ultimo.turno and aluno.turno != ultimo.turno:
                aluno.turno = ultimo.turno
                mudou = True
            if mudou:
                aluno._skip_auto_historico = True
                aluno.save()


@login_required
def lista_alunos_view(request):
    """
    Página /alunos/ com tabela completa de crianças, salas temáticas,
    destaques de turnos, status e alertas de desativação futura (warning).
    """
    today = timezone.localdate()
    search = request.GET.get('q', '').strip()
    classroom_filter = request.GET.get('classroom', '').strip()
    shift_filter = request.GET.get('shift', '').strip()
    status_filter = request.GET.get('status', 'all').strip()

    # Tratamento de POST para Cadastrar / Editar Aluno
    if request.method == 'POST':
        action = request.POST.get('action')
        aluno_id = request.POST.get('aluno_id')
        
        if action in ['create', 'update']:
            nome = request.POST.get('nome', '').strip()
            turma_id = request.POST.get('turma')
            turno = request.POST.get('turno', TurnoAluno.INTEGRAL)
            data_entrada_str = request.POST.get('data_entrada')
            data_desligamento_str = request.POST.get('data_desligamento')
            has_acompanhamento = request.POST.get('has_acompanhamento') == 'on'
            acompanhamento_obs = request.POST.get('acompanhamento_obs', '').strip()
            # Dias da semana e horários: checkboxes múltiplos com horários por dia (ex: Ter 15:00, Qui 16:00)
            dias_labels_map = {'seg': 'Seg', 'ter': 'Ter', 'qua': 'Qua', 'qui': 'Qui', 'sex': 'Sex'}
            acompanhamento_dias_list = request.POST.getlist('acompanhamento_dias')
            dias_formatados = []
            for d_val in ['seg', 'ter', 'qua', 'qui', 'sex']:
                if d_val in acompanhamento_dias_list:
                    h_val = request.POST.get(f'acompanhamento_hora_{d_val}', '').strip()
                    d_lbl = dias_labels_map.get(d_val, d_val.capitalize())
                    if h_val:
                        dias_formatados.append(f"{d_lbl} {h_val}")
                    else:
                        dias_formatados.append(d_lbl)
            acompanhamento_dias = ', '.join(dias_formatados)

            # Alergias (Múltipla seleção + Outros)
            alergias_list = [x.strip() for x in request.POST.getlist('alergias') if x.strip() and x != 'Outros']
            alergias_outro = request.POST.get('alergias_outro', '').strip()
            if alergias_outro:
                alergias_list.extend([x.strip() for x in alergias_outro.split(',') if x.strip()])
            alergias = ', '.join(dict.fromkeys(alergias_list))

            # Restrições Alimentares (Múltipla seleção + Outros)
            restricoes_list = [x.strip() for x in request.POST.getlist('restricoes_alimentares') if x.strip() and x != 'Outros']
            restricoes_outro = request.POST.get('restricoes_outro', '').strip()
            if restricoes_outro:
                restricoes_list.extend([x.strip() for x in restricoes_outro.split(',') if x.strip()])
            restricoes_alimentares = ', '.join(dict.fromkeys(restricoes_list))

            # Comorbidades / Condições de Saúde (Múltipla seleção + Outros)
            comorbidades_list = [x.strip() for x in request.POST.getlist('comorbidades') if x.strip() and x != 'Outros']
            comorbidades_outro = request.POST.get('comorbidades_outro', '').strip()
            if comorbidades_outro:
                comorbidades_list.extend([x.strip() for x in comorbidades_outro.split(',') if x.strip()])
            comorbidades = ', '.join(dict.fromkeys(comorbidades_list))

            nome_responsavel = request.POST.get('nome_responsavel', '').strip()
            cpf_responsavel = request.POST.get('cpf_responsavel', '').strip()
            telefone_responsavel = request.POST.get('telefone_responsavel', '').strip()
            email_responsavel = request.POST.get('email_responsavel', '').strip()
            nome_responsavel_2 = request.POST.get('nome_responsavel_2', '').strip()
            cpf_responsavel_2 = request.POST.get('cpf_responsavel_2', '').strip()
            telefone_responsavel_2 = request.POST.get('telefone_responsavel_2', '').strip()
            email_responsavel_2 = request.POST.get('email_responsavel_2', '').strip()
            ativo = request.POST.get('ativo') == 'on'

            # Órgãos Conveniados e de Lotação
            orgao_val = request.POST.get('orgao', '').strip()
            orgao_resp_val = request.POST.get('orgao_responsavel', '').strip()
            orgao_resp2_val = request.POST.get('orgao_responsavel_2', '').strip()

            def resolve_orgao(val):
                if not val or not str(val).strip():
                    return None
                val_s = str(val).strip()
                if val_s.isdigit():
                    obj = Orgao.objects.filter(id=int(val_s)).first()
                    if obj:
                        return obj
                obj = Orgao.objects.filter(nome__iexact=val_s).first()
                if not obj:
                    obj = Orgao.objects.filter(sigla__iexact=val_s).first()
                if not obj:
                    obj = Orgao.objects.create(nome=val_s)
                return obj

            orgao_obj = resolve_orgao(orgao_val)
            orgao_resp_obj = resolve_orgao(orgao_resp_val)
            orgao_resp2_obj = resolve_orgao(orgao_resp2_val)

            # Sincroniza órgão do aluno com o do 1º responsável se um deles não estiver preenchido
            if not orgao_obj and orgao_resp_obj:
                orgao_obj = orgao_resp_obj
            elif orgao_obj and not orgao_resp_obj:
                orgao_resp_obj = orgao_obj

            data_nascimento_str = request.POST.get('data_nascimento', '').strip()
            data_nascimento = datetime.strptime(data_nascimento_str, '%Y-%m-%d').date() if data_nascimento_str else None
            data_entrada = datetime.strptime(data_entrada_str, '%Y-%m-%d').date() if data_entrada_str else today
            data_desligamento = datetime.strptime(data_desligamento_str, '%Y-%m-%d').date() if data_desligamento_str else None
            turma = get_object_or_404(Turma, id=turma_id)

            if data_desligamento:
                if data_desligamento <= today:
                    ativo = False
                else:
                    ativo = True
            elif not ativo and not data_desligamento:
                data_desligamento = today

            if action == 'create':
                Aluno.objects.create(
                    nome=nome,
                    turma=turma,
                    turno=turno,
                    orgao=orgao_obj,
                    data_nascimento=data_nascimento,
                    data_entrada=data_entrada,
                    data_desligamento=data_desligamento,
                    has_acompanhamento=has_acompanhamento,
                    acompanhamento_obs=acompanhamento_obs,
                    acompanhamento_dias=acompanhamento_dias,
                    alergias=alergias,
                    restricoes_alimentares=restricoes_alimentares,
                    comorbidades=comorbidades,
                    nome_responsavel=nome_responsavel,
                    cpf_responsavel=cpf_responsavel,
                    telefone_responsavel=telefone_responsavel,
                    email_responsavel=email_responsavel,
                    orgao_responsavel=orgao_resp_obj,
                    nome_responsavel_2=nome_responsavel_2,
                    cpf_responsavel_2=cpf_responsavel_2,
                    telefone_responsavel_2=telefone_responsavel_2,
                    email_responsavel_2=email_responsavel_2,
                    orgao_responsavel_2=orgao_resp2_obj,
                    ativo=ativo
                )
                messages.success(request, f"Registro realizado com sucesso! Criança '{nome}' matriculada na Sala {turma.nome}.")
            elif action == 'update' and aluno_id:
                aluno = get_object_or_404(Aluno, id=aluno_id)
                data_realoc_str = request.POST.get('data_realocacao', '').strip()
                obs_realoc_str = request.POST.get('observacao_realocacao', '').strip()
                hist_manual_editado = request.POST.get('historico_manual_editado') == '1'
                hist_json_str = request.POST.get('historico_alocacao_json', '').strip()

                if hist_manual_editado and hist_json_str:
                    aluno._skip_auto_historico = True
                else:
                    if data_realoc_str:
                        try:
                            aluno._data_realocacao = datetime.strptime(data_realoc_str, '%Y-%m-%d').date()
                        except ValueError:
                            aluno._data_realocacao = today
                    if obs_realoc_str:
                        aluno._obs_realocacao = obs_realoc_str

                aluno.nome = nome
                aluno.turma = turma
                aluno.turno = turno
                aluno.orgao = orgao_obj
                aluno.data_nascimento = data_nascimento
                aluno.data_entrada = data_entrada
                aluno.data_desligamento = data_desligamento
                aluno.has_acompanhamento = has_acompanhamento
                aluno.acompanhamento_obs = acompanhamento_obs
                aluno.acompanhamento_dias = acompanhamento_dias
                aluno.alergias = alergias
                aluno.restricoes_alimentares = restricoes_alimentares
                aluno.comorbidades = comorbidades
                aluno.nome_responsavel = nome_responsavel
                aluno.cpf_responsavel = cpf_responsavel
                aluno.telefone_responsavel = telefone_responsavel
                aluno.email_responsavel = email_responsavel
                aluno.orgao_responsavel = orgao_resp_obj
                aluno.nome_responsavel_2 = nome_responsavel_2
                aluno.cpf_responsavel_2 = cpf_responsavel_2
                aluno.telefone_responsavel_2 = telefone_responsavel_2
                aluno.email_responsavel_2 = email_responsavel_2
                aluno.orgao_responsavel_2 = orgao_resp2_obj
                aluno.ativo = ativo
                aluno.save()

                if hist_manual_editado and hist_json_str:
                    _salvar_historico_manual_aluno(aluno, hist_json_str, sync_aluno_atual=False)

                messages.success(request, f"Registro atualizado com sucesso! Dados da criança '{aluno.nome}' foram salvos.")

            return redirect(request.get_full_path())

        elif action == 'save_historico_alocacao' and aluno_id:
            aluno = get_object_or_404(Aluno, id=aluno_id)
            hist_json_str = request.POST.get('historico_alocacao_json', '').strip()
            sync_atual = request.POST.get('sync_aluno_atual', '1') == '1'
            _salvar_historico_manual_aluno(aluno, hist_json_str, sync_aluno_atual=sync_atual)
            messages.success(request, f"Histórico de movimentação (Turma e Turno) de '{aluno.nome}' salvo com sucesso!")
            return redirect(request.get_full_path())

        elif action == 'toggle_active' and aluno_id:
            aluno = get_object_or_404(Aluno, id=aluno_id)
            deactivation_date_str = request.POST.get('deactivation_date')
            if aluno.is_ativo_hoje or aluno.ativo:
                aluno.ativo = False
                if deactivation_date_str:
                    aluno.data_desligamento = datetime.strptime(deactivation_date_str, '%Y-%m-%d').date()
                else:
                    aluno.data_desligamento = today
                msg_status = f"Desligamento de '{aluno.nome}' registrado com sucesso!"
            else:
                aluno.ativo = True
                aluno.data_desligamento = None
                msg_status = f"Matrícula de '{aluno.nome}' reativada com sucesso!"
            aluno.save()
            messages.success(request, msg_status)
            return redirect(request.get_full_path())

    alunos_qs = Aluno.objects.all().select_related('turma', 'orgao', 'orgao_responsavel', 'orgao_responsavel_2')

    is_prof = request.user.is_authenticated and getattr(request.user, 'is_professor', False)
    if is_prof:
        turmas_prof = request.user.turmas_como_professor.filter(ativo=True)
        alunos_qs = alunos_qs.filter(turma__in=turmas_prof)

    orgao_filter = request.GET.get('orgao', '').strip()
    if orgao_filter:
        if orgao_filter.isdigit():
            alunos_qs = alunos_qs.filter(
                Q(orgao_id=int(orgao_filter)) |
                Q(orgao_responsavel_id=int(orgao_filter)) |
                Q(orgao_responsavel_2_id=int(orgao_filter))
            )
        else:
            alunos_qs = alunos_qs.filter(
                Q(orgao__nome__icontains=orgao_filter) |
                Q(orgao__sigla__icontains=orgao_filter) |
                Q(orgao_responsavel__nome__icontains=orgao_filter) |
                Q(orgao_responsavel__sigla__icontains=orgao_filter) |
                Q(orgao_responsavel_2__nome__icontains=orgao_filter) |
                Q(orgao_responsavel_2__sigla__icontains=orgao_filter)
            )

    if search:
        alunos_qs = alunos_qs.filter(
            Q(nome__icontains=search) |
            Q(nome_responsavel__icontains=search) |
            Q(telefone_responsavel__icontains=search) |
            Q(email_responsavel__icontains=search) |
            Q(nome_responsavel_2__icontains=search) |
            Q(telefone_responsavel_2__icontains=search) |
            Q(email_responsavel_2__icontains=search) |
            Q(orgao__nome__icontains=search) |
            Q(orgao__sigla__icontains=search) |
            Q(orgao_responsavel__nome__icontains=search) |
            Q(orgao_responsavel__sigla__icontains=search) |
            Q(orgao_responsavel_2__nome__icontains=search) |
            Q(orgao_responsavel_2__sigla__icontains=search)
        )

    if classroom_filter:
        alunos_qs = alunos_qs.filter(
            Q(turma__nome__iexact=classroom_filter) | Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
        )

    if shift_filter and shift_filter != 'all':
        alunos_qs = alunos_qs.filter(turno=shift_filter)

    if status_filter == 'active':
        alunos_qs = alunos_qs.filter(ativo=True)
    elif status_filter == 'inactive':
        alunos_qs = alunos_qs.filter(ativo=False)

    alunos_qs = alunos_qs.order_by('nome')
    ordem_salas_map = {
        'amizade': 1,
        'união': 2,
        'uniao': 2,
        'felicidade': 3,
        'carinho': 4,
        'alegria': 5,
    }
    if is_prof:
        turmas_qs = sorted(request.user.turmas_como_professor.filter(ativo=True), key=lambda t: (ordem_salas_map.get(t.nome.lower().strip(), 99), t.nome))
    else:
        turmas_qs = sorted(Turma.objects.filter(ativo=True), key=lambda t: (ordem_salas_map.get(t.nome.lower().strip(), 99), t.nome))

    # Mapeamento de Cores Idênticas ao Dashboard por Sala
    cores_salas = {
        'amizade': {'bg': '#f5f3ff', 'color': '#7c3aed', 'border': '#ddd6fe', 'emoji': '🎨'},
        'união': {'bg': '#fffbeb', 'color': '#d97706', 'border': '#fde68a', 'emoji': '🤝'},
        'uniao': {'bg': '#fffbeb', 'color': '#d97706', 'border': '#fde68a', 'emoji': '🤝'},
        'felicidade': {'bg': '#fdf2f8', 'color': '#db2777', 'border': '#fbcfe8', 'emoji': '✨'},
        'carinho': {'bg': '#ecfdf5', 'color': '#059669', 'border': '#a7f3d0', 'emoji': '🧸'},
        'alegria': {'bg': '#eff6ff', 'color': '#2563eb', 'border': '#bfdbfe', 'emoji': '👶'},
    }

    # Prepara lista com metadados de status e desativação futura
    alunos_list = []
    for aluno in alunos_qs:
        nome_lower = aluno.turma.nome.lower().strip()
        turma_style = cores_salas.get(nome_lower, {'bg': '#f1f5f9', 'color': '#475569', 'border': '#cbd5e1', 'emoji': '🏫'})

        # Verifica se o desligamento é futuro (Warning)
        is_desligamento_futuro = bool(aluno.data_desligamento and aluno.data_desligamento > today)
        is_desligamento_passado = bool(aluno.data_desligamento and aluno.data_desligamento <= today)

        periodos_aloc = aluno.obter_periodos_turma_e_turno()

        alunos_list.append({
            'obj': aluno,
            'id': aluno.id,
            'nome': aluno.nome,
            'turma': aluno.turma,
            'turma_style': turma_style,
            'turno': aluno.get_turno_display(),
            'turno_raw': aluno.turno,
            'periodos_turma': periodos_aloc['periodos_turma'],
            'periodos_turno': periodos_aloc['periodos_turno'],
            'historico_alocacoes': periodos_aloc.get('historico_raw', []),
            'orgao': aluno.orgao,
            'is_orgao_central': aluno.is_orgao_central,
            'orgao_display': aluno.orgao_display,
            'orgao_responsavel': aluno.orgao_responsavel,
            'orgao_responsavel_display': aluno.orgao_responsavel_display,
            'orgao_responsavel_2': aluno.orgao_responsavel_2,
            'orgao_responsavel_2_display': aluno.orgao_responsavel_2_display,
            'data_nascimento': aluno.data_nascimento,
            'data_entrada': aluno.data_entrada,
            'data_desligamento': aluno.data_desligamento,
            'is_desligamento_futuro': is_desligamento_futuro,
            'is_desligamento_passado': is_desligamento_passado,
            'has_acompanhamento': aluno.has_acompanhamento,
            'acompanhamento_obs': aluno.acompanhamento_obs,
            'acompanhamento_dias': aluno.acompanhamento_dias or '',
            'alergias': aluno.alergias or '',
            'restricoes_alimentares': aluno.restricoes_alimentares or '',
            'comorbidades': aluno.comorbidades or '',
            'nome_responsavel': aluno.nome_responsavel or '',
            'cpf_responsavel': aluno.cpf_responsavel or '',
            'telefone_responsavel': aluno.telefone_responsavel or '',
            'email_responsavel': aluno.email_responsavel or '',
            'nome_responsavel_2': aluno.nome_responsavel_2 or '',
            'cpf_responsavel_2': aluno.cpf_responsavel_2 or '',
            'telefone_responsavel_2': aluno.telefone_responsavel_2 or '',
            'email_responsavel_2': aluno.email_responsavel_2 or '',
            'idade_formatada': aluno.idade_extenso,
            'is_aniversariante_hoje': aluno.is_aniversariante_hoje,
            'ativo': aluno.is_ativo_hoje,
        })

    # Dicionário JSON completo para os modais de edição e visualização de ficha
    alunos_map = {}
    for a in alunos_list:
        alunos_map[str(a['id'])] = {
            'id': a['id'],
            'nome': a['nome'],
            'turma_id': a['turma'].id if a['turma'] else None,
            'turma_nome': a['turma'].nome if a['turma'] else 'Sem Sala',
            'turno': a['turno'],
            'turno_raw': a['turno_raw'],
            'periodos_turma': a['periodos_turma'],
            'periodos_turno': a['periodos_turno'],
            'historico_alocacoes': a['historico_alocacoes'],
            'orgao_id': a['orgao'].id if a['orgao'] else (a['orgao_responsavel'].id if a['orgao_responsavel'] else ''),
            'orgao_nome': a['orgao'].nome if a['orgao'] else '',
            'orgao_sigla': a['orgao'].sigla if a['orgao'] else '',
            'is_orgao_central': a['is_orgao_central'],
            'orgao_display': a['orgao_display'],
            'orgao_responsavel_id': a['orgao_responsavel'].id if a['orgao_responsavel'] else '',
            'orgao_responsavel_nome': a['orgao_responsavel'].nome if a['orgao_responsavel'] else '',
            'orgao_responsavel_sigla': a['orgao_responsavel'].sigla if a['orgao_responsavel'] else '',
            'orgao_responsavel_display': a['orgao_responsavel_display'],
            'orgao_responsavel_2_id': a['orgao_responsavel_2'].id if a['orgao_responsavel_2'] else '',
            'orgao_responsavel_2_nome': a['orgao_responsavel_2'].nome if a['orgao_responsavel_2'] else '',
            'orgao_responsavel_2_sigla': a['orgao_responsavel_2'].sigla if a['orgao_responsavel_2'] else '',
            'orgao_responsavel_2_display': a['orgao_responsavel_2_display'],
            'data_nascimento': a['data_nascimento'].strftime('%Y-%m-%d') if a['data_nascimento'] else '',
            'data_nascimento_br': a['data_nascimento'].strftime('%d/%m/%Y') if a['data_nascimento'] else '',
            'idade_formatada': a['idade_formatada'],
            'is_aniversariante_hoje': a['is_aniversariante_hoje'],
            'data_entrada': a['data_entrada'].strftime('%Y-%m-%d') if a['data_entrada'] else '',
            'data_entrada_br': a['data_entrada'].strftime('%d/%m/%Y') if a['data_entrada'] else 'Não informada',
            'data_desligamento': a['data_desligamento'].strftime('%Y-%m-%d') if a['data_desligamento'] else '',
            'data_desligamento_br': a['data_desligamento'].strftime('%d/%m/%Y') if a['data_desligamento'] else '',
            'is_desligamento_futuro': a['is_desligamento_futuro'],
            'has_acompanhamento': a['has_acompanhamento'],
            'acompanhamento_obs': a['acompanhamento_obs'] or '',
            'acompanhamento_dias': a['acompanhamento_dias'] or '',
            'alergias': a['alergias'] or '',
            'restricoes_alimentares': a['restricoes_alimentares'] or '',
            'comorbidades': a['comorbidades'] or '',
            'nome_responsavel': a['nome_responsavel'] or '',
            'cpf_responsavel': a['cpf_responsavel'] or '',
            'telefone_responsavel': a['telefone_responsavel'] or '',
            'email_responsavel': a['email_responsavel'] or '',
            'nome_responsavel_2': a['nome_responsavel_2'] or '',
            'cpf_responsavel_2': a['cpf_responsavel_2'] or '',
            'telefone_responsavel_2': a['telefone_responsavel_2'] or '',
            'email_responsavel_2': a['email_responsavel_2'] or '',
            'ativo': a['ativo'],
        }

    aniversariantes_count = sum(1 for a in alunos_list if a['is_aniversariante_hoje'])
    orgaos_qs = Orgao.objects.filter(ativo=True).order_by('-is_central', 'nome')

    context = {
        'today': today.isoformat(),
        'alunos': alunos_list,
        'alunos_json': json.dumps(alunos_map),
        'total_count': len(alunos_list),
        'aniversariantes_count': aniversariantes_count,
        'turmas': turmas_qs,
        'orgaos': orgaos_qs,
        'orgao_filter': orgao_filter,
        'search': search,
        'classroom_filter': classroom_filter,
        'shift_filter': shift_filter,
        'status_filter': status_filter,
        'dias_semana': [
            ('seg', 'Segunda'),
            ('ter', 'Terça'),
            ('qua', 'Quarta'),
            ('qui', 'Quinta'),
            ('sex', 'Sexta'),
        ],
        'active_tab': 'students',
        'active_module': None,
    }
    return render(request, 'presencas/lista_alunos.html', context)


@login_required
def lista_turmas_view(request):
    """
    Página de Gestão, Criação e Edição de Turmas e Salas da Unidade Escolar.
    """
    from django.contrib.auth import get_user_model
    User = get_user_model()

    from accounts.models import UserRole

    if request.method == 'POST':
        # Somente Master Admin (ou Superuser) pode criar/editar turmas e vincular educadores
        if not (request.user.is_master_admin or request.user.is_superuser):
            messages.error(request, "Apenas Administradores Master têm permissão para cadastrar ou alterar turmas e vínculos de educadores.")
            return redirect('presencas:lista_turmas')

        action = request.POST.get('action')
        turma_id = request.POST.get('turma_id')

        if action in ['create', 'update']:
            nome = request.POST.get('nome', '').strip()
            faixa_etaria = request.POST.get('faixa_etaria', '').strip()
            ativo = request.POST.get('ativo') == 'on'
            professores_ids = request.POST.getlist('professores')
            auxiliares_ids = request.POST.getlist('auxiliares')

            if not nome:
                messages.error(request, "O nome da turma é obrigatório.")
                return redirect('presencas:lista_turmas')

            if action == 'create':
                if Turma.objects.filter(nome__iexact=nome).exists():
                    messages.error(request, f"Já existe uma turma cadastrada com o nome '{nome}'.")
                    return redirect('presencas:lista_turmas')

                turma = Turma.objects.create(
                    nome=nome,
                    faixa_etaria=faixa_etaria,
                    ativo=ativo
                )
                if professores_ids:
                    turma.professores.set(professores_ids)
                if auxiliares_ids:
                    turma.auxiliares.set(auxiliares_ids)
                messages.success(request, f"Turma '{turma.nome}' cadastrada com sucesso!")

            elif action == 'update':
                turma = get_object_or_404(Turma, id=turma_id)
                if Turma.objects.filter(nome__iexact=nome).exclude(id=turma.id).exists():
                    messages.error(request, f"Já existe outra turma com o nome '{nome}'.")
                    return redirect('presencas:lista_turmas')

                turma.nome = nome
                turma.faixa_etaria = faixa_etaria
                turma.ativo = ativo
                turma.save()
                turma.professores.set(professores_ids)
                turma.auxiliares.set(auxiliares_ids)
                messages.success(request, f"Turma '{turma.nome}' atualizada com sucesso!")

        elif action == 'toggle_active':
            turma = get_object_or_404(Turma, id=turma_id)
            turma.ativo = not turma.ativo
            turma.save()
            status_txt = "ativada" if turma.ativo else "desativada"
            messages.success(request, f"Turma '{turma.nome}' {status_txt} com sucesso!")

        return redirect('presencas:lista_turmas')

    turmas = Turma.objects.prefetch_related('professores', 'auxiliares', 'alunos').order_by('nome')
    
    professores_qs = User.objects.filter(is_active=True).filter(
        Q(role=UserRole.PROFESSOR) | Q(role__in=['pedagoga', 'COORDENADOR'])
    ).order_by('first_name', 'username')
    professores_disponiveis = professores_qs if professores_qs.exists() else User.objects.filter(is_active=True).order_by('first_name', 'username')

    auxiliares_qs = User.objects.filter(is_active=True, role=UserRole.AUXILIAR).order_by('first_name', 'username')
    auxiliares_disponiveis = auxiliares_qs if auxiliares_qs.exists() else User.objects.filter(is_active=True).order_by('first_name', 'username')

    context = {
        'turmas': turmas,
        'professores_disponiveis': professores_disponiveis,
        'auxiliares_disponiveis': auxiliares_disponiveis,
        'active_tab': 'classrooms',
        'active_module': None,
    }
    return render(request, 'presencas/lista_turmas.html', context)




@login_required
def caderno_seami_view(request, aba='faltas'):
    """
    Módulo II: Caderno SEAMI (/caderno-seami/<aba>/)
    Gerenciamento de Faltas, Atestados, Atrasos, Saídas Antecipadas e Espaço Materno
    (Sala de Amamentação e Sala de Extração).
    """
    today = timezone.localdate()
    if aba in ['espaco_materno', 'espaco-materno']:
        sala_param = (request.GET.get('sala') or request.POST.get('sala') or 'amamentacao').strip().lower()
        aba = 'extracao' if sala_param == 'extracao' else 'amamentacao'

    valid_abas = ['faltas', 'atestados', 'atrasos', 'saidas', 'amamentacao', 'extracao']
    if aba not in valid_abas:
        aba = 'faltas'

    is_espaco_materno = aba in ['amamentacao', 'extracao']

    # Mapeamento do tipo de ocorrência no banco
    tipo_map = {
        'faltas': TipoOcorrencia.FALTA,
        'atestados': TipoOcorrencia.ATESTADO,
        'atrasos': TipoOcorrencia.ATRASO,
        'saidas': TipoOcorrencia.SAIDA,
        'amamentacao': TipoOcorrencia.AMAMENTACAO,
        'extracao': TipoOcorrencia.EXTRACAO,
    }
    tipo_atual = tipo_map[aba]

    # Processamento de Formulário (POST: Criar / Editar / Excluir)
    if request.method == 'POST':
        action = request.POST.get('action')
        ocorrencia_id = request.POST.get('ocorrencia_id')

        if action == 'delete' and ocorrencia_id:
            if aba == 'amamentacao':
                ocorrencia = get_object_or_404(RegistroAmamentacao, id=ocorrencia_id)
            elif aba == 'extracao':
                ocorrencia = get_object_or_404(RegistroExtracao, id=ocorrencia_id)
            else:
                ocorrencia = get_object_or_404(OcorrenciaCaderno, id=ocorrencia_id)
            ocorrencia.delete()
            messages.success(request, "Registro excluído com sucesso!")
            return redirect(request.get_full_path())

        elif action in [
            'create_historico_amamentacao',
            'update_historico_amamentacao',
            'create_historico_extracao',
            'update_historico_extracao',
        ]:
            mes_ano = request.POST.get('mes-ano')
            quantidade_str = request.POST.get('quantidade', '0').strip()
            quantidade = int(quantidade_str) if quantidade_str.isdigit() else 0
            observacao = request.POST.get('observacao', '').strip()

            if mes_ano:
                try:
                    data = datetime.strptime(f"{mes_ano}-01", "%Y-%m-%d").date()
                except ValueError:
                    data = today
            else:
                data = today

            is_extracao_hist = (aba == 'extracao') or ('extracao' in action)
            model_hist = RegistroExtracao if is_extracao_hist else RegistroAmamentacao
            label_hist = "Sala de Extração" if is_extracao_hist else "Amamentação"

            if not observacao:
                if is_extracao_hist:
                    observacao = f"Quantitativo Total de Utilizações da Sala de Extração do Mês {data.strftime('%m/%Y')} (Histórico)"
                else:
                    observacao = f"Quantitativo Total de Amamentações do Mês {data.strftime('%m/%Y')} (Histórico)"

            if action in ['create_historico_amamentacao', 'create_historico_extracao']:
                existing_hist = model_hist.objects.filter(data=data).first()
                if existing_hist:
                    existing_hist.quantidade = quantidade
                    existing_hist.ano = data.year
                    existing_hist.mes = data.month
                    existing_hist.observacao = observacao
                    existing_hist.modificado_por = request.user
                    existing_hist.save()
                else:
                    model_hist.objects.create(
                        data=data,
                        quantidade=quantidade,
                        ano=data.year,
                        mes=data.month,
                        observacao=observacao,
                        registrado_por=request.user
                    )
                messages.success(request, f"Quantitativo mensal de {label_hist} ({data.strftime('%m/%Y')}) cadastrado com sucesso!")
            elif action in ['update_historico_amamentacao', 'update_historico_extracao'] and ocorrencia_id:
                reg = get_object_or_404(model_hist, id=ocorrencia_id)
                reg.data = data
                reg.ano = data.year
                reg.mes = data.month
                reg.quantidade = quantidade
                reg.observacao = observacao
                reg.modificado_por = request.user
                reg.save()
                messages.success(request, f"Quantitativo mensal de {label_hist} atualizado com sucesso!")

            return redirect(request.get_full_path())

        elif action in ['create', 'update']:
            tipo_form = request.POST.get('tipo', tipo_atual)

            # Se for registro do Espaço Materno (Sala de Amamentação ou Sala de Extração)
            if aba in ['amamentacao', 'extracao'] or tipo_form in ['amamentacao', 'extracao']:
                is_extracao_op = (tipo_form == 'extracao') or (aba == 'extracao' and tipo_form not in ['amamentacao', 'falta', 'atestado', 'atraso', 'saida'])
                target_model = RegistroExtracao if is_extracao_op else RegistroAmamentacao
                target_label = "Sala de Extração" if is_extracao_op else "Amamentação"

                data_str = request.POST.get('data')
                data = datetime.strptime(data_str, '%Y-%m-%d').date() if data_str else today
                quantidade_str = request.POST.get('quantidade', '1').strip()
                quantidade = int(quantidade_str) if quantidade_str.isdigit() else 1
                observacao = request.POST.get('observacao', '').strip()
                documento = request.FILES.get('documento')

                fer_materno = get_dia_nao_letivo(data)
                if fer_materno:
                    messages.warning(
                        request,
                        f"Indisponibilidade de funcionamento da creche: a data {data.strftime('%d/%m/%Y')} está classificada como {fer_materno.get_tipo_display()} ({fer_materno.descricao}). Não é permitido lançar registro de {target_label} em feriado/recesso."
                    )
                    return redirect(request.get_full_path())

                if action == 'create':
                    existing_day = target_model.objects.filter(data=data).first()
                    if existing_day:
                        existing_day.quantidade = quantidade
                        existing_day.ano = data.year
                        existing_day.mes = data.month
                        existing_day.observacao = observacao
                        if documento:
                            existing_day.anexo = documento
                            existing_day.attachment_name = documento.name
                            existing_day.attachment_type = documento.content_type if hasattr(documento, 'content_type') else ''
                        existing_day.modificado_por = request.user
                        existing_day.save()
                    else:
                        target_model.objects.create(
                            data=data,
                            quantidade=quantidade,
                            ano=data.year,
                            mes=data.month,
                            observacao=observacao,
                            anexo=documento,
                            attachment_name=documento.name if documento else '',
                            attachment_type=documento.content_type if documento and hasattr(documento, 'content_type') else '',
                            registrado_por=request.user
                        )
                    messages.success(request, f"Registro de {target_label} em {data.strftime('%d/%m/%Y')} salvo com sucesso!")
                elif action == 'update' and ocorrencia_id:
                    reg = get_object_or_404(target_model, id=ocorrencia_id)
                    reg.data = data
                    reg.ano = data.year
                    reg.mes = data.month
                    reg.quantidade = quantidade
                    reg.observacao = observacao
                    if documento:
                        reg.anexo = documento
                        reg.attachment_name = documento.name
                        reg.attachment_type = documento.content_type if hasattr(documento, 'content_type') else ''
                    reg.modificado_por = request.user
                    reg.save()
                    messages.success(request, f"Registro de {target_label} atualizado com sucesso!")

                return redirect(request.get_full_path())

            # Demais ocorrências do Caderno (Faltas, Atestados, Atrasos, Saídas) em OcorrenciaCaderno
            if tipo_form not in [c[0] for c in TipoOcorrencia.choices]:
                tipo_form = tipo_atual

            aluno_id = request.POST.get('aluno')
            turma_id = request.POST.get('turma')
            data_str = request.POST.get('data')
            data_fim_str = request.POST.get('data_fim')
            horario_str = request.POST.get('horario')
            horario_retorno_str = request.POST.get('horario_retorno')
            retorna = request.POST.get('retorna') in ['on', 'sim', 'true', 'True']

            if tipo_form == TipoOcorrencia.ATRASO:
                val_just = request.POST.get('justificado_atraso')
                if val_just is None:
                    val_just = request.POST.get('justificado')
                justificado = str(val_just).strip().lower() in ['on', 'sim', 'true', '1']

                val_avis = request.POST.get('avisado_atraso')
                if val_avis is None:
                    val_avis = request.POST.get('avisado_pais')
                avisado_pais = str(val_avis).strip().lower() in ['on', 'sim', 'true', '1']
            elif tipo_form == TipoOcorrencia.ATESTADO:
                justificado = True
                avisado_pais = str(request.POST.get('avisado_pais', '')).strip().lower() in ['on', 'sim', 'true', '1']
            else:
                justificado = str(request.POST.get('justificado', '')).strip().lower() in ['on', 'sim', 'true', '1']
                avisado_pais = str(request.POST.get('avisado_pais', '')).strip().lower() in ['on', 'sim', 'true', '1']

            if tipo_form in [TipoOcorrencia.FALTA, TipoOcorrencia.ATESTADO]:
                motivo_saude = str(request.POST.get('motivo_saude', '')).strip().lower() in ['on', 'sim', 'true', '1']
            else:
                motivo_saude = False

            cid = request.POST.get('cid', '').strip()
            motivo = request.POST.get('motivo', '').strip()
            quantidade = request.POST.get('quantidade', '').strip()
            observacao = request.POST.get('observacao', '').strip()
            documento = request.FILES.get('documento')

            resp_fam = request.POST.get('responsavel_familiar', '').strip()
            resp_staff = (request.POST.get('staff_auxiliar') or request.POST.get('responsavel_staff') or '').strip()
            if resp_fam or resp_staff:
                extras = []
                if resp_fam:
                    extras.append(f"Resp. Familiar: {resp_fam}")
                if resp_staff:
                    extras.append(f"Acompanhante: {resp_staff}")
                extra_txt = " | ".join(extras)
                if motivo:
                    motivo = f"{motivo} ({extra_txt})"
                else:
                    motivo = extra_txt

            # Resolve data inicial e data final priorizando os campos específicos de Atestado ou Falta
            if tipo_form == TipoOcorrencia.ATESTADO:
                atestado_inicio_str = request.POST.get('atestado_inicio', '').strip()
                if atestado_inicio_str:
                    data_str = atestado_inicio_str
            elif tipo_form == TipoOcorrencia.FALTA:
                falta_inicio_str = request.POST.get('falta_inicio', '').strip()
                falta_fim_str = request.POST.get('falta_fim', '').strip()
                if falta_inicio_str:
                    data_str = falta_inicio_str
                if falta_fim_str:
                    data_fim_str = falta_fim_str

            data = datetime.strptime(data_str, '%Y-%m-%d').date() if data_str else today
            data_fim = datetime.strptime(data_fim_str, '%Y-%m-%d').date() if data_fim_str else None

            dias_concedidos_str = request.POST.get('dias_concedidos', '').strip()
            if tipo_form == TipoOcorrencia.ATESTADO and dias_concedidos_str and data:
                try:
                    dias_val = int(dias_concedidos_str)
                    if dias_val >= 1:
                        data_fim = data + timedelta(days=dias_val - 1)
                except ValueError:
                    pass
            elif dias_concedidos_str and data and not data_fim:
                try:
                    dias_val = int(dias_concedidos_str)
                    if dias_val > 1:
                        data_fim = data + timedelta(days=dias_val - 1)
                except ValueError:
                    pass

            # Para Faltas e Atestados, data_fim é no mínimo igual a data inicial (default de 1 dia)
            if tipo_form in [TipoOcorrencia.FALTA, TipoOcorrencia.ATESTADO]:
                if not data_fim or data_fim < data:
                    data_fim = data
                if tipo_form == TipoOcorrencia.ATESTADO:
                    justificado = True

            horario = None
            if horario_str:
                try:
                    horario = datetime.strptime(horario_str, '%H:%M').time()
                except ValueError:
                    pass

            horario_retorno = None
            if horario_retorno_str and retorna:
                try:
                    horario_retorno = datetime.strptime(horario_retorno_str, '%H:%M').time()
                except ValueError:
                    pass

            aluno = Aluno.objects.filter(id=aluno_id).first() if aluno_id else None
            turma = aluno.turma if aluno else (Turma.objects.filter(id=turma_id).first() if turma_id else None)
            tipo_display = dict(TipoOcorrencia.choices).get(tipo_form, tipo_form.title())

            # =================================================================
            # VALIDAÇÃO DE FERIADOS / INDISPONIBILIDADE DE FUNCIONAMENTO DA CRECHE:
            # - Atrasos e Saídas Antecipadas não podem ocorrer em dia de feriado/recesso.
            # - Faltas cujo período inteiro caia apenas em feriado/recesso não devem ser lançadas.
            # - Atestados Médicos (ATESTADO) e Faltas de múltiplos dias que atravessem feriado
            #   NÃO são interrompidos, mas o sistema não coloca Falta Justificada no dia do feriado.
            # =================================================================
            if tipo_form in [TipoOcorrencia.ATRASO, TipoOcorrencia.SAIDA]:
                fer_dia = get_dia_nao_letivo(data, turma=turma)
                if fer_dia:
                    messages.warning(
                        request,
                        f"Indisponibilidade de funcionamento da creche: o dia {data.strftime('%d/%m/%Y')} está classificado como {fer_dia.get_tipo_display()} ({fer_dia.descricao}). Não é permitido lançar {tipo_display} em feriados/recessos."
                    )
                    return redirect(request.get_full_path())
            elif tipo_form == TipoOcorrencia.FALTA:
                eff_fim = data_fim or data
                tem_dia_letivo_util = False
                d_cursor = data
                fer_encontrado = None
                while d_cursor <= eff_fim:
                    if d_cursor.weekday() < 5:
                        fer_c = get_dia_nao_letivo(d_cursor, turma=turma)
                        if fer_c:
                            fer_encontrado = fer_encontrado or fer_c
                        else:
                            tem_dia_letivo_util = True
                            break
                    d_cursor += timedelta(days=1)

                if not tem_dia_letivo_util and fer_encontrado:
                    messages.warning(
                        request,
                        f"Indisponibilidade de funcionamento da creche: a data informada ({data.strftime('%d/%m/%Y')}) está classificada como {fer_encontrado.get_tipo_display()} ({fer_encontrado.descricao}). Os feriados não devem ter registros de presença ou ausência."
                    )
                    return redirect(request.get_full_path())

            # =================================================================
            # VALIDAÇÃO DE DUPLICIDADE:
            # - Uma mesma criança não pode ter 2 faltas no mesmo dia/período.
            # - Uma mesma criança não pode ter 2 atestados no mesmo período.
            # - Uma mesma criança não pode ter 2 atrasos no mesmo dia.
            # - Saídas antecipadas apenas em turnos distintos (manhã vs tarde por horário).
            # =================================================================
            if aluno:
                exclude_id = int(ocorrencia_id) if (action == 'update' and ocorrencia_id) else None

                if tipo_form in [TipoOcorrencia.FALTA, TipoOcorrencia.ATESTADO]:
                    effective_fim = data_fim or data
                    dup_ausencia = OcorrenciaCaderno.objects.filter(
                        aluno=aluno,
                        tipo__in=[TipoOcorrencia.FALTA, TipoOcorrencia.ATESTADO],
                        data__lte=effective_fim
                    ).filter(
                        Q(data_fim__gte=data) | (Q(data_fim__isnull=True) & Q(data__gte=data))
                    )
                    if exclude_id:
                        dup_ausencia = dup_ausencia.exclude(id=exclude_id)

                    if dup_ausencia.exists():
                        f_exist = dup_ausencia.first()
                        periodo_txt = f_exist.periodo_formatado
                        tipo_exist_nome = "Atestado Médico" if f_exist.tipo == TipoOcorrencia.ATESTADO else "Falta"
                        messages.warning(
                            request,
                            f"Atenção: A criança {aluno.nome} já possui registro de {tipo_exist_nome} cadastrado neste período ({periodo_txt}). Não é permitido lançar ausências sobrepostas para as mesmas datas."
                        )
                        return redirect(request.get_full_path())

                elif tipo_form == TipoOcorrencia.ATRASO:
                    dup_atraso = OcorrenciaCaderno.objects.filter(
                        aluno=aluno,
                        tipo=TipoOcorrencia.ATRASO,
                        data=data
                    )
                    if exclude_id:
                        dup_atraso = dup_atraso.exclude(id=exclude_id)

                    if dup_atraso.exists():
                        messages.warning(
                            request,
                            f"Atenção: A criança {aluno.nome} já possui registro de Atraso no dia {data.strftime('%d/%m/%Y')}. Não é permitido lançar mais de um atraso na mesma data."
                        )
                        return redirect(request.get_full_path())

                elif tipo_form == TipoOcorrencia.SAIDA:
                    # Função auxiliar para classificar turno pelo horário:
                    # Antes das 12:30 -> Matutino (Manhã) | A partir das 12:30 -> Vespertino (Tarde)
                    def classificar_turno(h):
                        if not h:
                            return None
                        if h.hour < 12 or (h.hour == 12 and h.minute <= 30):
                            return 'matutino'
                        return 'vespertino'

                    novo_turno = classificar_turno(horario)
                    dup_saida = OcorrenciaCaderno.objects.filter(
                        aluno=aluno,
                        tipo=TipoOcorrencia.SAIDA,
                        data=data
                    )
                    if exclude_id:
                        dup_saida = dup_saida.exclude(id=exclude_id)

                    if dup_saida.exists():
                        if not novo_turno:
                            messages.warning(
                                request,
                                f"Atenção: A criança {aluno.nome} já possui Saída Antecipada registrada em {data.strftime('%d/%m/%Y')}. Para registrar outra saída, informe o horário exato para verificação de turnos distintos."
                            )
                            return redirect(request.get_full_path())

                        tem_mesmo_turno = False
                        turnos_existentes = set()
                        for s_exist in dup_saida:
                            t_exist = classificar_turno(s_exist.horario)
                            if t_exist:
                                turnos_existentes.add(t_exist)
                                if t_exist == novo_turno:
                                    tem_mesmo_turno = True
                            else:
                                tem_mesmo_turno = True

                        if tem_mesmo_turno:
                            turno_label = "Matutino (Manhã)" if novo_turno == 'matutino' else "Vespertino (Tarde)"
                            messages.warning(
                                request,
                                f"Atenção: A criança {aluno.nome} já possui Saída Antecipada no turno {turno_label} no dia {data.strftime('%d/%m/%Y')}. Saídas antecipadas são permitidas apenas em turnos distintos (Manhã e Tarde)."
                            )
                            return redirect(request.get_full_path())

                        if len(turnos_existentes) >= 2:
                            messages.warning(
                                request,
                                f"Atenção: A criança {aluno.nome} já possui saídas antecipadas registradas em ambos os turnos (Manhã e Tarde) para {data.strftime('%d/%m/%Y')}."
                            )
                            return redirect(request.get_full_path())

            tipo_display = dict(TipoOcorrencia.choices).get(tipo_form, tipo_form.title())

            if action == 'create':
                OcorrenciaCaderno.objects.create(
                    tipo=tipo_form,
                    aluno=aluno,
                    turma=turma,
                    data=data,
                    data_fim=data_fim,
                    horario=horario,
                    horario_retorno=horario_retorno,
                    retorna=retorna,
                    justificado=justificado,
                    avisado_pais=avisado_pais,
                    motivo_saude=motivo_saude,
                    cid=cid,
                    motivo=motivo,
                    quantidade=quantidade,
                    observacao=observacao,
                    documento=documento,
                    registrado_por=request.user
                )
                nome_aluno = aluno.nome if aluno else "Geral"
                messages.success(request, f"Registro realizado com sucesso! ({tipo_display} — {nome_aluno})")
            elif action == 'update' and ocorrencia_id:
                oc = get_object_or_404(OcorrenciaCaderno, id=ocorrencia_id)
                oc.tipo = tipo_form
                oc.aluno = aluno
                oc.turma = turma
                oc.data = data
                oc.data_fim = data_fim
                oc.horario = horario
                oc.horario_retorno = horario_retorno
                oc.retorna = retorna
                oc.justificado = justificado
                oc.avisado_pais = avisado_pais
                oc.motivo_saude = motivo_saude
                oc.cid = cid
                oc.motivo = motivo
                oc.quantidade = quantidade
                oc.observacao = observacao
                if documento:
                    oc.documento = documento
                oc.modificado_por = request.user
                oc.save()
                messages.success(request, f"Registro de {tipo_display} atualizado com sucesso!")

            return redirect(request.get_full_path())

    # Filtros GET
    search = request.GET.get('q', '').strip()
    classroom_filter = request.GET.get('classroom', '').strip()

    turmas_qs = Turma.objects.filter(ativo=True).order_by('nome')
    alunos_qs = Aluno.objects.filter(ativo=True).select_related('turma').order_by('nome')

    # Paleta de Cores das Turmas
    cores_salas = {
        'amizade': {'bg': '#f5f3ff', 'color': '#7c3aed', 'border': '#ddd6fe', 'emoji': '🎨'},
        'união': {'bg': '#fffbeb', 'color': '#d97706', 'border': '#fde68a', 'emoji': '🤝'},
        'uniao': {'bg': '#fffbeb', 'color': '#d97706', 'border': '#fde68a', 'emoji': '🤝'},
        'felicidade': {'bg': '#fdf2f8', 'color': '#db2777', 'border': '#fbcfe8', 'emoji': '✨'},
        'carinho': {'bg': '#ecfdf5', 'color': '#059669', 'border': '#a7f3d0', 'emoji': '🧸'},
        'alegria': {'bg': '#eff6ff', 'color': '#2563eb', 'border': '#bfdbfe', 'emoji': '👶'},
    }

    # Títulos e Metadados da Aba
    tab_info = {
        'faltas': {'title': 'Faltas Declaradas', 'subtitle': 'Registro de faltas pontuais ou prolongadas, justificativas e atestados.', 'icon': 'calendar-x', 'color': 'var(--color-faltas)'},
        'atestados': {'title': 'Atestados Médicos', 'subtitle': 'Controle de atestados com CID, períodos de afastamento e anexos.', 'icon': 'activity', 'color': 'var(--color-atestados)'},
        'atrasos': {'title': 'Atrasos de Entrada', 'subtitle': 'Registro de tolerância excedida, horários e motivos declarados.', 'icon': 'clock', 'color': 'var(--color-atrasos)'},
        'saidas': {'title': 'Saídas Antecipadas', 'subtitle': 'Controle de saídas precoces e previsão de retorno no mesmo dia.', 'icon': 'log-out', 'color': 'var(--color-saidas)'},
        'amamentacao': {'title': 'Espaço Materno · Sala de Amamentação', 'subtitle': 'Módulo Espaço Materno — Registro de sessões de amamentação, atendimento a lactantes e observações.', 'icon': 'heart', 'color': 'var(--color-amamentacao)'},
        'extracao': {'title': 'Espaço Materno · Sala de Extração', 'subtitle': 'Módulo Espaço Materno — Registro de utilização da Sala de Extração e armazenamento de leite materno.', 'icon': 'droplet', 'color': '#9333ea'},
    }

    ocorrencias_list = []
    historico_amamentacao = []
    chart_labels = []
    chart_data = []
    meses_consolidado_json = []
    espaco_materno_resumo = {}

    # Se a aba pertencer ao ESPAÇO MATERNO (Sala de Amamentação ou Sala de Extração)
    if is_espaco_materno:
        amam_totals = RegistroAmamentacao.objects.aggregate(total_qty=Sum('quantidade'), total_dias=Count('id'))
        extr_totals = RegistroExtracao.objects.aggregate(total_qty=Sum('quantidade'), total_dias=Count('id'))
        espaco_materno_resumo = {
            'amamentacao_total': amam_totals['total_qty'] or 0,
            'amamentacao_dias': amam_totals['total_dias'] or 0,
            'extracao_total': extr_totals['total_qty'] or 0,
            'extracao_dias': extr_totals['total_dias'] or 0,
            'geral_total': (amam_totals['total_qty'] or 0) + (extr_totals['total_qty'] or 0),
        }

        target_model = RegistroExtracao if aba == 'extracao' else RegistroAmamentacao
        style_badge = (
            {'bg': '#faf5ff', 'color': '#9333ea', 'border': '#e9d5ff', 'emoji': '🍼'}
            if aba == 'extracao'
            else {'bg': '#fdf2f8', 'color': '#db2777', 'border': '#fbcfe8', 'emoji': '🤱'}
        )

        materno_qs = target_model.objects.all().select_related('registrado_por', 'modificado_por')
        if search:
            materno_qs = materno_qs.filter(
                Q(observacao__icontains=search) |
                Q(attachment_name__icontains=search)
            )
        materno_qs = materno_qs.order_by('-data')

        for item in materno_qs:
            ocorrencias_list.append({
                'obj': item,
                'id': item.id,
                'aluno': None,
                'turma': None,
                'turma_style': style_badge,
                'data': item.data,
                'data_fim': None,
                'periodo': item.data.strftime('%d/%m/%Y'),
                'horario': '',
                'horario_retorno': '',
                'retorna': False,
                'justificado': False,
                'avisado_pais': False,
                'motivo_saude': False,
                'cid': '',
                'motivo': '',
                'quantidade': item.quantidade,
                'observacao': item.observacao,
                'documento': item.anexo,
                'attachment_name': item.attachment_name,
                'registrado_por': item.registrado_por,
                'registrado_por_display': item.registrado_por_display or 'Sistema / Importado',
                'modificado_por': item.modificado_por,
                'modificado_por_display': (item.modificado_por.get_full_name() or item.modificado_por.username) if item.modificado_por else '',
                'criado_em': item.criado_em,
                'atualizado_em': item.atualizado_em,
            })

        # Agrupamento Mensal para Série Histórica
        mensais_qs = (
            target_model.objects.values('ano', 'mes')
            .annotate(
                total_quantity=Sum('quantidade'),
                dias_count=Count('id')
            )
            .order_by('-ano', '-mes')
        )

        historico_amamentacao = [
            {
                'month_key': f"{m['ano']:04d}-{m['mes']:02d}",
                'month_label': f"{m['mes']:02d}/{m['ano']}",
                'total_quantity': m['total_quantity'] or 0,
                'entries_count': m['dias_count'],
                'is_daily_sum': True,
                'observacao': f"Somatório de {m['dias_count']} registro(s) no mês",
                'id': None
            }
            for m in mensais_qs
        ]

        meses_pdf_data = sorted(historico_amamentacao, key=lambda x: x['month_key'])
        meses_consolidado_json = [
            {
                'month_key': m['month_key'],
                'month_label': m['month_label'],
                'total_quantity': m['total_quantity'],
                'is_daily_sum': m['is_daily_sum'],
                'observacao': m['observacao'],
            }
            for m in meses_pdf_data
        ]
        chart_labels = [m['month_label'] for m in meses_pdf_data]
        chart_data = [m['total_quantity'] for m in meses_pdf_data]

    else:
        # Faltas, Atestados, Atrasos e Saídas buscam da model OcorrenciaCaderno
        ocorrencias_qs = OcorrenciaCaderno.objects.filter(tipo=tipo_atual).select_related('aluno', 'turma', 'registrado_por', 'modificado_por')

        if classroom_filter:
            ocorrencias_qs = ocorrencias_qs.filter(
                Q(turma__nome__iexact=classroom_filter) | Q(turma_id=classroom_filter if classroom_filter.isdigit() else None)
            )

        if search:
            ocorrencias_qs = ocorrencias_qs.filter(
                Q(aluno__nome__icontains=search) |
                Q(motivo__icontains=search) |
                Q(cid__icontains=search) |
                Q(observacao__icontains=search)
            )

        for item in ocorrencias_qs.order_by('-data'):
            nome_sala = item.turma.nome.lower().strip() if item.turma else ''
            turma_style = cores_salas.get(nome_sala, {'bg': '#f1f5f9', 'color': '#475569', 'border': '#cbd5e1', 'emoji': '🏫'})
            ocorrencias_list.append({
                'obj': item,
                'id': item.id,
                'aluno': item.aluno,
                'turma': item.turma,
                'turma_style': turma_style,
                'data': item.data,
                'data_fim': item.data_fim,
                'periodo': item.periodo_formatado,
                'horario': item.horario.strftime('%H:%M') if item.horario else '',
                'horario_retorno': item.horario_retorno.strftime('%H:%M') if item.horario_retorno else '',
                'retorna': item.retorna,
                'justificado': item.justificado,
                'avisado_pais': item.avisado_pais,
                'motivo_saude': item.motivo_saude,
                'cid': item.cid,
                'motivo': item.motivo,
                'quantidade': item.quantidade,
                'observacao': item.observacao,
                'documento': item.documento,
                'attachment_name': item.attachment_name,
                'registrado_por': item.registrado_por,
                'registrado_por_display': item.registrado_por_display or 'Sistema / Importado',
                'modificado_por': item.modificado_por,
                'modificado_por_display': (item.modificado_por.get_full_name() or item.modificado_por.username) if item.modificado_por else '',
                'criado_em': item.criado_em,
                'atualizado_em': item.atualizado_em,
            })

    context = {
        'today': today.isoformat(),
        'active_tab_nav': aba,
        'is_espaco_materno': is_espaco_materno,
        'espaco_materno_resumo': espaco_materno_resumo,
        'tab_info': tab_info.get(aba, tab_info['faltas']),
        'ocorrencias': ocorrencias_list,
        'total_count': len(ocorrencias_list),
        'turmas': turmas_qs,
        'alunos': alunos_qs,
        'search': search,
        'classroom_filter': classroom_filter,
        'active_tab': 'seami_control',
        'active_module': 'amamentacao' if is_espaco_materno else aba,
        'historico_amamentacao': historico_amamentacao,
        'meses_consolidado_json': json.dumps(meses_consolidado_json),
        'chart_labels': json.dumps(chart_labels),
        'chart_data': json.dumps(chart_data),
    }
    return render(request, 'presencas/caderno_seami.html', context)


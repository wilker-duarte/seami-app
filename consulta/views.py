from django.shortcuts import render
from django.views.decorators.cache import never_cache
from core.views import build_dashboard_context, build_relatorios_context


@never_cache
def consulta_publica_view(request):
    """
    Portal de Consulta Externa SEAMI (Público, Read-Only, Sem Login).
    Apresenta exatamente:
    1. Dashboard da página inicial (sincronizado em tempo real com o Painel Geral)
    2. Relatórios do Caderno SEAMI (Relatórios Analíticos)
    """
    active_tab = request.GET.get('tab', 'dashboard').strip()
    if active_tab not in ['dashboard', 'relatorios']:
        active_tab = 'dashboard'

    if active_tab == 'relatorios':
        context = build_relatorios_context(request, is_public=True)
        context['is_public'] = True
        context['active_tab'] = 'relatorios'
    else:
        context = build_dashboard_context(request, is_public=True)
        context['is_public'] = True
        context['active_tab'] = 'dashboard'

    return render(request, 'consulta/painel.html', context)

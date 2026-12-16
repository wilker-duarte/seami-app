from django.urls import path
from .views import dashboard_view, relatorios_view, central_exportacao_view
from .enfermaria_views import (
    enfermaria_dashboard_view,
    enfermaria_novo_atendimento_view,
    enfermaria_editar_atendimento_view,
    enfermaria_deletar_atendimento_view,
    enfermaria_aluno_info_api
)
from .admin_views import (
    central_administrativa_view,
    salvar_orgao_api,
    toggle_orgao_status_api,
    excluir_orgao_api,
    atualizar_status_item_acordo_api,
)
from .contratos_views import (
    gestao_contratual_view,
    contrato_detalhe_view,
    contrato_form_view,
    salvar_contrato_api,
    excluir_contrato_api,
    baixar_anexos_contrato_zip,
    excluir_anexo_contrato_api,
    salvar_fatura_contrato_api,
    atualizar_status_fatura_api,
    excluir_fatura_contrato_api,
    finalizar_competencia_contrato_api,
    salvar_empenho_contrato_api,
    atualizar_status_empenho_api,
    excluir_empenho_contrato_api,
)
from .nutricao_views import (
    nutricao_view,
    salvar_nutricao_api,
    excluir_nutricao_api,
    exportar_nutricao_csv,
)

app_name = 'core'

urlpatterns = [
    path('', dashboard_view, name='dashboard'),
    path('relatorios/', relatorios_view, name='relatorios'),
    path('exportacao/', central_exportacao_view, name='exportacao'),
    
    # Central Administrativa
    path('administracao/', central_administrativa_view, name='central_administrativa'),
    path('administracao/orgaos/salvar/', salvar_orgao_api, name='salvar_orgao_api'),
    path('administracao/orgaos/<int:orgao_id>/toggle/', toggle_orgao_status_api, name='toggle_orgao_status_api'),
    path('administracao/orgaos/<int:orgao_id>/excluir/', excluir_orgao_api, name='excluir_orgao_api'),
    path('administracao/orgaos/acordo-item/<int:item_id>/status/', atualizar_status_item_acordo_api, name='atualizar_status_item_acordo_api'),

    # Módulo V: Nutrição (Controle Diário de Refeições)
    path('nutricao/', nutricao_view, name='nutricao'),
    path('nutricao/salvar/', salvar_nutricao_api, name='salvar_nutricao_api'),
    path('nutricao/excluir/', excluir_nutricao_api, name='excluir_nutricao_api'),
    path('nutricao/exportar-csv/', exportar_nutricao_csv, name='exportar_nutricao_csv'),

    # Módulo VI: Gestão Contratual (Contratos, Faturas & Convênios)
    path('gestao-contratual/', gestao_contratual_view, name='gestao_contratual'),
    path('gestao-contratual/contratos/novo/', contrato_form_view, name='contrato_novo'),
    path('gestao-contratual/contratos/<int:contrato_id>/', contrato_detalhe_view, name='contrato_detalhe'),
    path('gestao-contratual/contratos/<int:contrato_id>/editar/', contrato_form_view, name='contrato_editar'),
    path('gestao-contratual/contratos/salvar/', salvar_contrato_api, name='salvar_contrato_api'),
    path('gestao-contratual/contratos/<int:contrato_id>/excluir/', excluir_contrato_api, name='excluir_contrato_api'),
    path('gestao-contratual/contratos/<int:contrato_id>/anexos/baixar-zip/', baixar_anexos_contrato_zip, name='baixar_anexos_contrato_zip'),
    path('gestao-contratual/anexos/<int:anexo_id>/excluir/', excluir_anexo_contrato_api, name='excluir_anexo_contrato_api'),
    path('gestao-contratual/contratos/<int:contrato_id>/faturas/salvar/', salvar_fatura_contrato_api, name='salvar_fatura_contrato_api'),
    path('gestao-contratual/contratos/<int:contrato_id>/competencias/finalizar/', finalizar_competencia_contrato_api, name='finalizar_competencia_contrato_api'),
    path('gestao-contratual/faturas/<int:fatura_id>/status/', atualizar_status_fatura_api, name='atualizar_status_fatura_api'),
    path('gestao-contratual/faturas/<int:fatura_id>/excluir/', excluir_fatura_contrato_api, name='excluir_fatura_contrato_api'),
    path('gestao-contratual/contratos/<int:contrato_id>/empenhos/salvar/', salvar_empenho_contrato_api, name='salvar_empenho_contrato_api'),
    path('gestao-contratual/empenhos/<int:empenho_id>/status/', atualizar_status_empenho_api, name='atualizar_status_empenho_api'),
    path('gestao-contratual/empenhos/<int:empenho_id>/excluir/', excluir_empenho_contrato_api, name='excluir_empenho_contrato_api'),

    # Módulo III: Enfermagem
    path('enfermaria/', enfermaria_dashboard_view, name='enfermaria'),
    path('enfermaria/novo/', enfermaria_novo_atendimento_view, name='enfermaria_novo'),
    path('enfermaria/<int:atendimento_id>/editar/', enfermaria_editar_atendimento_view, name='enfermaria_editar'),
    path('enfermaria/<int:atendimento_id>/deletar/', enfermaria_deletar_atendimento_view, name='enfermaria_deletar'),
    path('enfermaria/aluno/<int:aluno_id>/info/', enfermaria_aluno_info_api, name='enfermaria_aluno_info'),
]


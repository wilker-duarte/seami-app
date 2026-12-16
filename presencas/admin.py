from django.contrib import admin
from django.utils.html import format_html
from django.db.models import Q
from core.admin_export import ExportActionMixin
from .models import (
    Turma, Aluno, DiarioDeClasse, RegistroPresenca,
    OcorrenciaCaderno, RegistroAmamentacao, RegistroExtracao, HistoricoFrequenciaMensal,
    AtendimentoEnfermaria, DiaNaoLetivo, Orgao, ItemAcordoOrgao, HistoricoAlocacaoAluno,
    Contrato, FaturaContrato, AnexoContrato, RegistroNutricao
)


class RegistroPresencaInline(admin.TabularInline):
    model = RegistroPresenca
    extra = 0
    fields = ('aluno', 'status', 'observacao')
    readonly_fields = ('aluno',)
    can_delete = False


class ItemAcordoOrgaoInline(admin.TabularInline):
    model = ItemAcordoOrgao
    extra = 1
    fields = ('descricao', 'quantidade', 'status', 'numero_patrimonio', 'data_recebimento')


@admin.register(Orgao)
class OrgaoAdmin(ExportActionMixin, admin.ModelAdmin):
    list_display = ('nome', 'sigla', 'is_central', 'get_total_alunos', 'get_total_pais', 'ativo', 'criado_em')
    list_filter = ('is_central', 'ativo')
    search_fields = ('nome', 'sigla', 'descricao')
    list_editable = ('is_central', 'ativo')
    inlines = [ItemAcordoOrgaoInline]

    def get_total_alunos(self, obj):
        return obj.alunos.count()
    get_total_alunos.short_description = 'Total de Alunos'

    def get_total_pais(self, obj):
        return obj.alunos_responsavel_1.count() + obj.alunos_responsavel_2.count()
    get_total_pais.short_description = 'Total de Responsáveis'


@admin.register(Turma)
class TurmaAdmin(ExportActionMixin, admin.ModelAdmin):
    list_display = ('nome', 'faixa_etaria', 'get_total_alunos', 'get_professores_display', 'get_auxiliares_display', 'ativo', 'criado_em')
    list_filter = ('ativo',)
    search_fields = ('nome', 'faixa_etaria')
    filter_horizontal = ('professores', 'auxiliares')

    def get_total_alunos(self, obj):
        return obj.alunos.count()
    get_total_alunos.short_description = 'Total de Alunos'


class HistoricoAlocacaoAlunoInline(admin.TabularInline):
    model = HistoricoAlocacaoAluno
    extra = 0
    fields = ('turma', 'turma_nome', 'turno', 'data_inicio', 'data_fim', 'observacao')


@admin.register(Aluno)
class AlunoAdmin(ExportActionMixin, admin.ModelAdmin):
    list_display = ('nome', 'turma', 'turno', 'orgao', 'orgao_responsavel', 'data_entrada', 'data_desligamento', 'has_acompanhamento', 'ativo')
    list_filter = ('turma', 'turno', 'orgao', 'orgao_responsavel', 'has_acompanhamento', 'ativo')
    search_fields = (
        'nome', 'nome_responsavel', 'cpf_responsavel', 'telefone_responsavel', 'email_responsavel',
        'nome_responsavel_2', 'cpf_responsavel_2', 'telefone_responsavel_2', 'email_responsavel_2',
        'orgao__nome', 'orgao__sigla', 'orgao_responsavel__nome', 'orgao_responsavel__sigla',
        'acompanhamento_obs'
    )
    list_editable = ('ativo',)
    inlines = [HistoricoAlocacaoAlunoInline]


@admin.register(DiaNaoLetivo)
class DiaNaoLetivoAdmin(ExportActionMixin, admin.ModelAdmin):
    list_display = ('tipo', 'descricao', 'data_inicio', 'data_fim', 'turma', 'exibir_registrado_por', 'criado_em')
    list_filter = ('tipo', 'turma', 'data_inicio')
    search_fields = ('descricao', 'turma__nome', 'registrado_por_nome')
    date_hierarchy = 'data_inicio'

    def exibir_registrado_por(self, obj):
        return obj.registrado_por_display or '-'
    exibir_registrado_por.short_description = 'Registrado por'


@admin.register(DiarioDeClasse)
class DiarioDeClasseAdmin(ExportActionMixin, admin.ModelAdmin):
    list_display = ('turma', 'data', 'turno', 'total_presentes', 'total_faltas', 'exibir_registrado_por', 'criado_em')
    list_filter = ('turma', 'turno', 'data')
    search_fields = ('turma__nome', 'observacao', 'registrado_por_nome')
    date_hierarchy = 'data'
    inlines = [RegistroPresencaInline]

    def exibir_registrado_por(self, obj):
        return obj.registrado_por_display or '-'
    exibir_registrado_por.short_description = 'Registrado por'


@admin.register(RegistroPresenca)
class RegistroPresencaAdmin(ExportActionMixin, admin.ModelAdmin):
    list_display = ('aluno', 'turma', 'data', 'status', 'exibir_registrado_por', 'criado_em')
    list_filter = ('status', 'data', 'turma')
    search_fields = ('aluno__nome', 'turma__nome', 'observacao', 'registrado_por_nome')
    date_hierarchy = 'data'
    list_per_page = 50

    def exibir_registrado_por(self, obj):
        return obj.registrado_por_display or '-'
    exibir_registrado_por.short_description = 'Registrado por'


class TemAnexoFilter(admin.SimpleListFilter):
    title = 'Possui Anexo'
    parameter_name = 'tem_anexo'

    def lookups(self, request, model_admin):
        return (
            ('sim', 'Com Anexo (Documento)'),
            ('nao', 'Sem Anexo'),
        )

    def queryset(self, request, queryset):
        if self.value() == 'sim':
            return queryset.exclude(documento='').exclude(documento__isnull=True)
        elif self.value() == 'nao':
            return queryset.filter(Q(documento='') | Q(documento__isnull=True))
        return queryset


class TemAnexoAmamentacaoFilter(admin.SimpleListFilter):
    title = 'Possui Anexo'
    parameter_name = 'tem_anexo'

    def lookups(self, request, model_admin):
        return (
            ('sim', 'Com Anexo'),
            ('nao', 'Sem Anexo'),
        )

    def queryset(self, request, queryset):
        if self.value() == 'sim':
            return queryset.exclude(anexo='').exclude(anexo__isnull=True)
        elif self.value() == 'nao':
            return queryset.filter(Q(anexo='') | Q(anexo__isnull=True))
        return queryset


@admin.register(OcorrenciaCaderno)
class OcorrenciaCadernoAdmin(ExportActionMixin, admin.ModelAdmin):
    list_display = ('id', 'tipo', 'aluno', 'turma', 'data', 'data_fim', 'justificado', 'motivo_saude', 'ver_documento', 'exibir_registrado_por', 'criado_em', 'modificado_por', 'atualizado_em')
    list_filter = (TemAnexoFilter, 'tipo', 'turma', 'justificado', 'motivo_saude', 'data')
    search_fields = ('aluno__nome', 'turma__nome', 'motivo', 'cid', 'observacao', 'attachment_name', 'registrado_por_nome')
    date_hierarchy = 'data'
    readonly_fields = ('preview_documento',)
    list_per_page = 50

    def exibir_registrado_por(self, obj):
        return obj.registrado_por_display or '-'
    exibir_registrado_por.short_description = 'Registrado por'

    def ver_documento(self, obj):
        if obj.documento:
            nome = obj.attachment_name or "Ver Anexo"
            return format_html('<a href="{}" target="_blank" style="font-weight: 700; color: #0284c7; text-decoration: underline;">📄 {}</a>', obj.documento.url, nome[:30])
        return "-"
    ver_documento.short_description = 'Anexo'

    def preview_documento(self, obj):
        if obj.documento:
            return format_html('<a href="{}" target="_blank" class="button" style="padding: 6px 12px; background: #0284c7; color: white; border-radius: 4px; text-decoration: none; font-weight: bold;">Abrir Documento em Nova Aba</a>', obj.documento.url)
        return "Nenhum arquivo anexado."
    preview_documento.short_description = 'Visualização do Documento'


@admin.register(RegistroAmamentacao)
class RegistroAmamentacaoAdmin(ExportActionMixin, admin.ModelAdmin):
    list_display = ('id', 'data', 'quantidade', 'ano', 'mes', 'ver_anexo', 'exibir_registrado_por', 'criado_em', 'modificado_por', 'atualizado_em')
    list_filter = (TemAnexoAmamentacaoFilter, 'ano', 'mes', 'data')
    search_fields = ('observacao', 'attachment_name', 'registrado_por_nome')
    date_hierarchy = 'data'
    list_per_page = 50

    def exibir_registrado_por(self, obj):
        return obj.registrado_por_display or '-'
    exibir_registrado_por.short_description = 'Registrado por'

    def ver_anexo(self, obj):
        if obj.anexo:
            nome = obj.attachment_name or "Ver Anexo"
            return format_html('<a href="{}" target="_blank" style="font-weight: 700; color: #db2777; text-decoration: underline;">📄 {}</a>', obj.anexo.url, nome[:30])
        return "-"
    ver_anexo.short_description = 'Anexo'


@admin.register(RegistroExtracao)
class RegistroExtracaoAdmin(ExportActionMixin, admin.ModelAdmin):
    list_display = ('id', 'data', 'quantidade', 'ano', 'mes', 'ver_anexo', 'exibir_registrado_por', 'criado_em', 'modificado_por', 'atualizado_em')
    list_filter = (TemAnexoAmamentacaoFilter, 'ano', 'mes', 'data')
    search_fields = ('observacao', 'attachment_name', 'registrado_por_nome')
    date_hierarchy = 'data'
    list_per_page = 50

    def exibir_registrado_por(self, obj):
        return obj.registrado_por_display or '-'
    exibir_registrado_por.short_description = 'Registrado por'

    def ver_anexo(self, obj):
        if obj.anexo:
            nome = obj.attachment_name or "Ver Anexo"
            return format_html('<a href="{}" target="_blank" style="font-weight: 700; color: #9333ea; text-decoration: underline;">📄 {}</a>', obj.anexo.url, nome[:30])
        return "-"
    ver_anexo.short_description = 'Anexo'


@admin.register(HistoricoFrequenciaMensal)
class HistoricoFrequenciaMensalAdmin(ExportActionMixin, admin.ModelAdmin):
    list_display = ('mes_ano', 'ano', 'mes', 'matriculados', 'presentes_media', 'ausentes_media', 'taxa_frequencia')
    list_filter = ('ano', 'mes')
    search_fields = ('mes_ano', 'observacao')
    ordering = ('-ano', '-mes')


@admin.register(AtendimentoEnfermaria)
class AtendimentoEnfermariaAdmin(ExportActionMixin, admin.ModelAdmin):
    list_display = ('aluno', 'data_atendimento', 'horario', 'motivo', 'saida_imediata', 'retornara_dia_seguinte', 'data_retorno_prevista', 'cid', 'ativo', 'exibir_registrado_por')
    list_filter = ('saida_imediata', 'retornara_dia_seguinte', 'ativo', 'data_atendimento', 'motivo')
    search_fields = ('aluno__nome', 'motivo', 'motivo_detalhado', 'cid', 'observacoes_medicas', 'registrado_por__first_name', 'registrado_por__last_name', 'registrado_por__username')
    date_hierarchy = 'data_atendimento'

    def exibir_registrado_por(self, obj):
        return obj.registrado_por_display or '-'
    exibir_registrado_por.short_description = 'Registrado por'


class FaturaContratoInline(admin.TabularInline):
    model = FaturaContrato
    extra = 1
    fields = ('competencia', 'numero_fatura', 'numero_processo', 'numero_empenho', 'valor', 'data_emissao', 'data_vencimento', 'data_pagamento', 'status')


class AnexoContratoInline(admin.TabularInline):
    model = AnexoContrato
    extra = 1
    fields = ('nome_arquivo', 'arquivo', 'criado_em')
    readonly_fields = ('criado_em',)


@admin.register(Contrato)
class ContratoAdmin(ExportActionMixin, admin.ModelAdmin):
    list_display = ('numero_contrato', 'numero_processo_sei', 'empresa_contratada', 'valor_mensal', 'valor_anual', 'numero_empenho', 'status', 'criado_em')
    list_filter = ('status', 'data_inicio', 'data_fim')
    search_fields = ('numero_contrato', 'numero_processo_sei', 'objeto', 'empresa_contratada', 'numero_empenho')
    inlines = [FaturaContratoInline, AnexoContratoInline]


@admin.register(AnexoContrato)
class AnexoContratoAdmin(ExportActionMixin, admin.ModelAdmin):
    list_display = ('contrato', 'nome_arquivo', 'arquivo', 'criado_em')
    list_filter = ('contrato', 'criado_em')
    search_fields = ('nome_arquivo', 'contrato__numero_contrato', 'contrato__objeto')


@admin.register(FaturaContrato)
class FaturaContratoAdmin(ExportActionMixin, admin.ModelAdmin):
    list_display = ('contrato', 'competencia', 'numero_fatura', 'numero_processo', 'numero_empenho', 'valor', 'status', 'data_emissao', 'data_pagamento')
    list_filter = ('status', 'contrato', 'data_emissao')
    search_fields = ('numero_fatura', 'numero_processo', 'competencia', 'numero_empenho', 'contrato__numero_contrato', 'contrato__objeto')


@admin.register(RegistroNutricao)
class RegistroNutricaoAdmin(ExportActionMixin, admin.ModelAdmin):
    list_display = ('data', 'colacao', 'almoco', 'lanche', 'jantar', 'total_dia', 'exibir_registrado_por', 'atualizado_em')
    list_filter = ('data',)
    search_fields = ('observacao', 'registrado_por_nome')
    date_hierarchy = 'data'

    def exibir_registrado_por(self, obj):
        return obj.registrado_por_display or '-'
    exibir_registrado_por.short_description = 'Registrado por'

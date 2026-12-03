from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('presencas', '0028_itemacordoorgao_numero_patrimonio'),
    ]

    operations = [
        migrations.CreateModel(
            name='Contrato',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('numero_contrato', models.CharField(max_length=100, verbose_name='Nº do Contrato')),
                ('numero_processo_sei', models.CharField(blank=True, default='', max_length=120, verbose_name='Nº Processo SEI')),
                ('objeto', models.TextField(verbose_name='Objeto do Contrato')),
                ('empresa_contratada', models.CharField(blank=True, default='', max_length=200, verbose_name='Empresa / Fornecedor')),
                ('valor_mensal', models.DecimalField(decimal_places=2, default=0, max_digits=14, verbose_name='Valor Mensal (R$)')),
                ('valor_anual', models.DecimalField(decimal_places=2, default=0, max_digits=14, verbose_name='Valor Anual (R$)')),
                ('numero_empenho', models.CharField(blank=True, default='', max_length=120, verbose_name='Número do Empenho')),
                ('data_inicio', models.DateField(blank=True, null=True, verbose_name='Início da Vigência')),
                ('data_fim', models.DateField(blank=True, null=True, verbose_name='Término da Vigência')),
                ('status', models.CharField(choices=[('vigente', 'Vigente'), ('em_renovacao', 'Em Renovação'), ('suspenso', 'Suspenso'), ('encerrado', 'Encerrado')], default='vigente', max_length=25, verbose_name='Status')),
                ('observacoes', models.TextField(blank=True, default='', verbose_name='Observações')),
                ('registrado_por_nome', models.CharField(blank=True, default='', max_length=150, verbose_name='Registrado por (Nome)')),
                ('criado_em', models.DateTimeField(auto_now_add=True)),
                ('atualizado_em', models.DateTimeField(auto_now=True)),
                ('registrado_por', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='contratos_registrados', to=settings.AUTH_USER_MODEL, verbose_name='Registrado por')),
            ],
            options={
                'verbose_name': 'Contrato',
                'verbose_name_plural': 'Contratos',
                'ordering': ['-criado_em', 'numero_contrato'],
            },
        ),
        migrations.CreateModel(
            name='FaturaContrato',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('competencia', models.CharField(max_length=40, verbose_name='Competência / Mês de Referência')),
                ('numero_fatura', models.CharField(max_length=100, verbose_name='Nº da Fatura / Nota Fiscal')),
                ('numero_empenho', models.CharField(blank=True, default='', max_length=120, verbose_name='Número do Empenho (Opcional)')),
                ('valor', models.DecimalField(decimal_places=2, default=0, max_digits=14, verbose_name='Valor da Fatura (R$)')),
                ('data_emissao', models.DateField(blank=True, null=True, verbose_name='Data de Emissão')),
                ('data_vencimento', models.DateField(blank=True, null=True, verbose_name='Data de Vencimento')),
                ('data_pagamento', models.DateField(blank=True, null=True, verbose_name='Data de Pagamento')),
                ('status', models.CharField(choices=[('pendente', 'Pendente / A Conferir'), ('atestada', 'Atestada'), ('paga', 'Paga / Liquidada'), ('glosada', 'Com Glosa / Divergência')], default='pendente', max_length=25, verbose_name='Situação da Fatura')),
                ('observacao', models.TextField(blank=True, default='', verbose_name='Observação')),
                ('documento', models.FileField(blank=True, max_length=500, null=True, upload_to='attachments/faturas/', verbose_name='Arquivo da Fatura / NF')),
                ('criado_em', models.DateTimeField(auto_now_add=True)),
                ('atualizado_em', models.DateTimeField(auto_now=True)),
                ('contrato', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='faturas', to='presencas.contrato', verbose_name='Contrato')),
            ],
            options={
                'verbose_name': 'Fatura de Contrato',
                'verbose_name_plural': 'Faturas de Contratos',
                'ordering': ['-data_emissao', '-id'],
            },
        ),
        migrations.CreateModel(
            name='RegistroNutricao',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('data', models.DateField(db_index=True, unique=True, verbose_name='Data da Contagem')),
                ('colacao', models.PositiveIntegerField(default=0, verbose_name='Colação (Qtd. Crianças)')),
                ('almoco', models.PositiveIntegerField(default=0, verbose_name='Almoço (Qtd. Crianças)')),
                ('lanche', models.PositiveIntegerField(default=0, verbose_name='Lanche (Qtd. Crianças)')),
                ('jantar', models.PositiveIntegerField(default=0, verbose_name='Jantar (Qtd. Crianças)')),
                ('observacao', models.TextField(blank=True, default='', verbose_name='Observações')),
                ('registrado_por_nome', models.CharField(blank=True, default='', max_length=150, verbose_name='Registrado por (Nome)')),
                ('criado_em', models.DateTimeField(auto_now_add=True)),
                ('atualizado_em', models.DateTimeField(auto_now=True)),
                ('modificado_por', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='registros_nutricao_modificados', to=settings.AUTH_USER_MODEL, verbose_name='Última modificação por')),
                ('registrado_por', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='registros_nutricao', to=settings.AUTH_USER_MODEL, verbose_name='Registrado por')),
            ],
            options={
                'verbose_name': 'Registro de Nutrição',
                'verbose_name_plural': 'Registros de Nutrição',
                'ordering': ['-data'],
            },
        ),
    ]

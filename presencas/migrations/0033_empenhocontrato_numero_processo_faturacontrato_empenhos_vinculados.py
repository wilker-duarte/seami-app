# Generated manually for SEAMI: múltiplos empenhos por fatura e nº do processo no empenho

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('presencas', '0032_aluno_cpf_responsavel_faturacontrato_numero_processo'),
    ]

    operations = [
        migrations.AddField(
            model_name='empenhocontrato',
            name='numero_processo',
            field=models.CharField(blank=True, default='', max_length=120, verbose_name='Nº do Processo (SEI)'),
        ),
        migrations.AddField(
            model_name='faturacontrato',
            name='empenhos_vinculados',
            field=models.JSONField(blank=True, default=list, verbose_name='Empenhos Vinculados (Múltiplos)'),
        ),
        migrations.AlterField(
            model_name='faturacontrato',
            name='numero_empenho',
            field=models.CharField(blank=True, default='', max_length=300, verbose_name='Número(s) do(s) Empenho(s)'),
        ),
    ]

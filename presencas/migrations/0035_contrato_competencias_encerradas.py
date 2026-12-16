# Generated manually for SEAMI: fechamento manual de competências nas faturas de contratos

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('presencas', '0034_merge_0033_empenhos_e_motivo_saude'),
    ]

    operations = [
        migrations.AddField(
            model_name='contrato',
            name='competencias_encerradas',
            field=models.JSONField(blank=True, default=list, verbose_name='Competências Finalizadas Manualmente (YYYY-MM)'),
        ),
    ]

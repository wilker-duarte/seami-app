# Generated manually for SEAMI updates: CPF dos responsáveis e Nº do Processo nas faturas

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('presencas', '0031_empenhocontrato_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='aluno',
            name='cpf_responsavel',
            field=models.CharField(blank=True, default='', max_length=20, verbose_name='CPF do Responsável'),
        ),
        migrations.AddField(
            model_name='aluno',
            name='cpf_responsavel_2',
            field=models.CharField(blank=True, default='', max_length=20, verbose_name='CPF do 2º Responsável'),
        ),
        migrations.AddField(
            model_name='faturacontrato',
            name='numero_processo',
            field=models.CharField(blank=True, default='', max_length=120, verbose_name='Nº do Processo (Pagamento)'),
        ),
    ]

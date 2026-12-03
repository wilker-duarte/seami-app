from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('presencas', '0029_gestao_contratual_e_nutricao'),
    ]

    operations = [
        migrations.CreateModel(
            name='AnexoContrato',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('arquivo', models.FileField(max_length=500, upload_to='attachments/contratos/', verbose_name='Arquivo Anexo')),
                ('nome_arquivo', models.CharField(blank=True, default='', max_length=255, verbose_name='Nome do Arquivo')),
                ('criado_em', models.DateTimeField(auto_now_add=True)),
                ('contrato', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='anexos', to='presencas.contrato', verbose_name='Contrato')),
            ],
            options={
                'verbose_name': 'Anexo de Contrato',
                'verbose_name_plural': 'Anexos de Contratos',
                'ordering': ['-criado_em', '-id'],
            },
        ),
    ]

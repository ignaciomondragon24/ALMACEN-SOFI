from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('stocks', '0030_release_barcodes_inactivos_otra_vez'),
    ]

    operations = [
        migrations.AddField(
            model_name='stockmovement',
            name='excluida_de_perdidas',
            field=models.BooleanField(
                default=False,
                help_text='Si está marcada, el movimiento no suma en los reportes de pérdidas (se usa al "poner pérdidas en cero" tras la carga inicial). El historial/kardex de stock no se modifica.',
                verbose_name='Excluida de pérdidas',
            ),
        ),
    ]

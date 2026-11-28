"""
Stocks Models - Products, Categories, Units of Measure, Stock Movements
"""
from django.db import models
from django.conf import settings
from django.core.validators import MinValueValidator
from django.core.exceptions import ValidationError
from decimal import Decimal
import random
import string


# Sufijo aplicado al barcode al hacer soft-delete. Libera el valor original
# para que pueda reutilizarse, pero conserva trazabilidad del código viejo.
DELETED_BARCODE_MARKER = '_deleted_'


def _release_barcode(barcode, pk):
    """Construye el barcode sufijado para soft-delete.

    Idempotente: si el código ya tiene el marcador, lo deja igual (evita
    doble-sufijo si se "elimina" un registro ya soft-deleted).
    """
    if not barcode:
        return barcode
    if DELETED_BARCODE_MARKER in barcode:
        return barcode
    return f'{barcode}{DELETED_BARCODE_MARKER}{pk}'


def liberar_barcode_de_inactivos(barcode, exclude_pk=None):
    """Libera `barcode` si lo retiene un producto o empaque INACTIVO.

    Los buscadores y el POS ignoran lo inactivo ("el código no existe"), pero
    la restricción única de la BD (y la validación de Django) lo siguen
    contando, y crear un producto nuevo falla con "ya existe". Acá se le
    agrega el sufijo `_deleted_<pk>` al registro inactivo (no se borra nada).
    No toca nunca productos/empaques activos. Devuelve cuántos liberó.
    """
    barcode = (barcode or '').strip()
    if not barcode:
        return 0
    liberados = 0
    productos = Product.objects.filter(barcode=barcode, is_active=False)
    if exclude_pk:
        productos = productos.exclude(pk=exclude_pk)
    for prod in productos:
        # Sus empaques activos también (se desactivan y se liberan en delete()).
        for pkg in prod.packagings.filter(is_active=True):
            pkg.delete()
        Product.objects.filter(pk=prod.pk).update(
            barcode=_release_barcode(prod.barcode, prod.pk))
        liberados += 1
    for pkg in ProductPackaging.objects.filter(barcode=barcode).filter(
            models.Q(is_active=False) | models.Q(product__is_active=False)):
        ProductPackaging.objects.filter(pk=pkg.pk).update(
            is_active=False, barcode=_release_barcode(pkg.barcode, pkg.pk))
        liberados += 1
    return liberados


class ProductCategory(models.Model):
    """Product category model."""
    
    name = models.CharField(
        'Nombre',
        max_length=100,
        unique=True
    )
    description = models.TextField(
        'Descripción',
        blank=True
    )
    parent = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='subcategories',
        verbose_name='Categoría Padre'
    )
    default_margin_percent = models.DecimalField(
        'Margen por defecto (%)',
        max_digits=8,
        decimal_places=2,
        default=30.00,
        validators=[MinValueValidator(Decimal('0'))]
    )
    color = models.CharField(
        'Color',
        max_length=7,
        default='#3498db',
        help_text='Código hexadecimal del color'
    )
    is_active = models.BooleanField(
        'Activo',
        default=True
    )
    created_at = models.DateTimeField(
        'Fecha de creación',
        auto_now_add=True
    )
    updated_at = models.DateTimeField(
        'Última actualización',
        auto_now=True
    )
    
    class Meta:
        verbose_name = 'Categoría'
        verbose_name_plural = 'Categorías'
        ordering = ['name']
    
    def __str__(self):
        if self.parent:
            return f'{self.parent.name} > {self.name}'
        return self.name
    
    @property
    def full_path(self):
        """Return full category path."""
        if self.parent:
            return f'{self.parent.full_path} > {self.name}'
        return self.name
    
    @property
    def product_count(self):
        """Return number of products in this category."""
        return self.products.filter(is_active=True).count()


class UnitOfMeasure(models.Model):
    """Unit of measure model."""
    
    UNIT_TYPES = [
        ('unit', 'Unidad'),
        ('weight', 'Peso'),
        ('volume', 'Volumen'),
        ('length', 'Longitud'),
    ]
    
    name = models.CharField(
        'Nombre',
        max_length=50,
        unique=True
    )
    abbreviation = models.CharField(
        'Abreviatura',
        max_length=10
    )
    symbol = models.CharField(
        'Símbolo',
        max_length=5,
        blank=True
    )
    unit_type = models.CharField(
        'Tipo',
        max_length=20,
        choices=UNIT_TYPES,
        default='unit'
    )
    is_active = models.BooleanField(
        'Activo',
        default=True
    )
    
    class Meta:
        verbose_name = 'Unidad de Medida'
        verbose_name_plural = 'Unidades de Medida'
        ordering = ['name']

    def __str__(self):
        return f'{self.name} ({self.abbreviation})'

    @classmethod
    def kilogramo(cls):
        """La unidad "Kilogramo" — todo producto por peso (is_granel=True) la
        usa siempre, sin importar qué haya elegido el usuario en el
        desplegable: el precio de venta de un producto por peso ES por
        kilo, así que la unidad no puede decir otra cosa (evita el caso real
        de un producto por peso quedando con Unidad="unidad", que en la
        lista de precios se lee como "por pieza" en vez de "por kilo")."""
        uom, _ = cls.objects.get_or_create(
            name='Kilogramo', defaults={'abbreviation': 'kg', 'unit_type': 'weight'},
        )
        return uom


class Product(models.Model):
    """Product model."""
    
    sku = models.CharField(
        'SKU',
        max_length=50,
        unique=True,
        blank=True
    )
    barcode = models.CharField(
        'Código de Barras',
        max_length=50,
        unique=True,
        blank=True,
        null=True
    )
    name = models.CharField(
        'Nombre',
        max_length=200
    )
    description = models.TextField(
        'Descripción',
        blank=True
    )
    category = models.ForeignKey(
        ProductCategory,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='products',
        verbose_name='Categoría'
    )
    unit_of_measure = models.ForeignKey(
        UnitOfMeasure,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='products',
        verbose_name='Unidad de Medida'
    )
    
    # Prices
    purchase_price = models.DecimalField(
        'Precio de Compra',
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0'))]
    )
    sale_price = models.DecimalField(
        'Precio de Venta',
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))]
    )
    sale_price_100g = models.DecimalField(
        'Precio por 100g (menos de 1/4 kilo)',
        max_digits=10,
        decimal_places=2,
        default=Decimal('0'),
        help_text='Precio de venta por 100g para compras chicas (menos de 1/4 kilo) — '
                   'normalmente más caro que el proporcional al precio por kilo, para '
                   'compensar el trabajo extra de vender de a poco. '
                   '0 = calcularlo proporcional al precio por kilo (por defecto).'
    )
    sale_price_250g = models.DecimalField(
        'Precio por 250g',
        max_digits=10,
        decimal_places=2,
        default=Decimal('0'),
        help_text='Precio de venta por 250g (1/4 kg). 0 = calcularlo proporcional al precio por kilo.'
    )
    sale_price_500g = models.DecimalField(
        'Precio por 500g',
        max_digits=10,
        decimal_places=2,
        default=Decimal('0'),
        help_text='Precio de venta por 500g (1/2 kg). 0 = calcularlo proporcional al precio por kilo.'
    )
    oferta_price_250g = models.DecimalField(
        'Precio de Oferta por 250g',
        max_digits=10,
        decimal_places=2,
        default=Decimal('0'),
        help_text='Precio de oferta por 250g, en pesos. 0 = sin oferta (se cobra el precio normal).'
    )
    oferta_price_500g = models.DecimalField(
        'Precio de Oferta por 500g',
        max_digits=10,
        decimal_places=2,
        default=Decimal('0'),
        help_text='Precio de oferta por 500g, en pesos. 0 = sin oferta (se cobra el precio normal).'
    )
    cost_price = models.DecimalField(
        'Costo Promedio',
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0'))]
    )
    
    # Stock
    current_stock = models.DecimalField(
        'Stock Actual',
        max_digits=12,
        decimal_places=3,
        default=0
    )
    min_stock = models.DecimalField(
        'Stock Mínimo',
        max_digits=12,
        decimal_places=3,
        default=0,
        help_text='Alerta cuando el stock llegue a este nivel'
    )
    max_stock = models.PositiveIntegerField(
        'Stock Máximo',
        null=True,
        blank=True
    )
    
    # Additional info
    location = models.CharField(
        'Ubicación',
        max_length=50,
        blank=True,
        help_text='Ubicación física en el almacén'
    )
    image = models.ImageField(
        'Imagen',
        upload_to='products/',
        blank=True,
        null=True
    )
    is_active = models.BooleanField(
        'Activo',
        default=True
    )
    is_quick_access = models.BooleanField(
        'Acceso Rápido POS',
        default=False,
        help_text='Mostrar como botón de acceso rápido en el POS'
    )
    quick_access_color = models.CharField(
        'Color Acceso Rápido',
        max_length=7,
        default='#3498db',
        help_text='Código hexadecimal del color para botón POS'
    )
    quick_access_icon = models.CharField(
        'Icono Acceso Rápido',
        max_length=50,
        default='fa-box',
        help_text='Clase de icono Font Awesome'
    )
    quick_access_position = models.PositiveIntegerField(
        'Posición Acceso Rápido',
        default=0
    )
    
    # is_bulk/allow_sell_by_amount/bulk_unit: concepto de "venta a granel"
    # separado de is_granel, sin uso real (0 productos en producción). No
    # confundir con is_granel pese al nombre parecido — ver plan
    # `sharded-honking-quilt.md`.
    is_bulk = models.BooleanField(
        'Producto a Granel',
        default=False,
        help_text='Productos que se venden por peso (gomitas, fiambres, etc)'
    )
    allow_sell_by_amount = models.BooleanField(
        'Permite Venta por Monto',
        default=False,
        help_text='Permite ingresar "$500 de producto" y calcular la cantidad'
    )
    bulk_unit = models.CharField(
        'Unidad de Granel',
        max_length=10,
        choices=[
            ('kg', 'Kilogramo'),
            ('g', 'Gramo'),
            ('lt', 'Litro'),
            ('ml', 'Mililitro'),
        ],
        default='kg',
        blank=True
    )

    # Venta por peso (rediseño 2026-09-25): `is_granel` es el checkbox "Se
    # vende por peso" del producto — sale_price/cost_price pasan a ser "por
    # kilo" (ver price_for_grams). Los 4 campos del sistema VIEJO
    # (granel_caramelera, es_deposito_caramelera, granel_price_weight_grams,
    # weighted_avg_cost_per_gram) se borraron en la Migración B de la Fase 3
    # una vez migrados los datos reales — ver stocks/migrations/0025 y 0026,
    # y el plan `sharded-honking-quilt.md`. La app `granel` sigue en el repo
    # como historial, sin usarse.
    is_granel = models.BooleanField(
        'Se vende por peso',
        default=False,
        help_text='Producto que se vende fraccionado por peso (fiambre, dietética, etc.)'
    )
    weight_per_unit_grams = models.DecimalField(
        'Gramos por Pieza',
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        blank=True,
        help_text='Solo informativo: cuántos gramos pesa cada pieza al recibir mercadería'
    )
    marca = models.CharField(
        'Marca',
        max_length=200,
        blank=True,
        help_text='Marca del producto (útil para diferenciar productos por peso del mismo tipo)'
    )

    # Parent-child relationship for presentations
    parent_product = models.ForeignKey(
        'self',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='child_products',
        verbose_name='Producto Padre',
        help_text='Para cajas/bultos, indica el producto individual que contiene'
    )
    units_per_package = models.PositiveIntegerField(
        'Unidades por Paquete',
        default=1,
        help_text='Cuántas unidades del producto hijo contiene (ej: 24 para caja de 24)'
    )
    
    # Timestamps
    created_at = models.DateTimeField(
        'Fecha de creación',
        auto_now_add=True
    )
    updated_at = models.DateTimeField(
        'Última actualización',
        auto_now=True
    )
    
    class Meta:
        verbose_name = 'Producto'
        verbose_name_plural = 'Productos'
        ordering = ['name']
        indexes = [
            models.Index(fields=['sku']),
            models.Index(fields=['barcode']),
            models.Index(fields=['name']),
            models.Index(fields=['is_active']),
            models.Index(fields=['current_stock']),
        ]
    
    def __str__(self):
        return self.name

    def clean(self):
        """Garantiza que al menos uno de barcode o sku esté presente.

        save() autogenera SKU si quedó vacío, así que esta validación corre
        a nivel form (ModelForm.full_clean) para forzar al usuario a definir
        un identificador antes de auto-generar uno aleatorio.
        """
        super().clean()
        barcode_val = (self.barcode or '').strip()
        sku_val = (self.sku or '').strip()
        if not barcode_val and not sku_val:
            raise ValidationError({
                'barcode': 'Debe ingresar un código de barras o un SKU manual.',
                'sku': 'Debe ingresar un código de barras o un SKU manual.',
            })

    # Campos del Product que se reflejan en el unit packaging. Si una
    # llamada a save() toca alguno de estos, propagamos al unit_pkg. Stock
    # u otros campos NO disparan el sync (ahorra queries en hot paths como
    # cascadas de stock o ajustes de inventario).
    _UNIT_PKG_SYNC_FIELDS = frozenset({
        'name', 'sale_price', 'cost_price', 'purchase_price', 'barcode',
    })

    def save(self, *args, **kwargs):
        update_fields = kwargs.get('update_fields')

        # Auto-generate SKU if not provided
        if not self.sku:
            self.sku = self.generate_sku()
        # Empty barcode must be None for PostgreSQL unique constraint
        if not self.barcode:
            self.barcode = None
        # Ensure weight_per_unit_grams is never None (PostgreSQL NOT NULL)
        if self.weight_per_unit_grams is None:
            self.weight_per_unit_grams = Decimal('0.00')

        # Un producto inactivo NO puede retener su código de barras: la BD lo
        # sigue considerando único (el POS/buscadores lo ignoran por estar
        # inactivo, pero crear otro con ese código falla con "ya existe").
        # Pasa al destildar "Activo" en el formulario o en el admin, que no
        # pasan por delete().
        if not self.is_active and self.pk and self.barcode:
            released = _release_barcode(self.barcode, self.pk)
            if released != self.barcode:
                self.barcode = released
                if update_fields is not None:
                    kwargs['update_fields'] = list(update_fields) + ['barcode']
                    update_fields = kwargs['update_fields']

        super().save(*args, **kwargs)

        # Y sus empaques activos tampoco (mismo motivo).
        if not self.is_active and self.pk:
            for pkg in self.packagings.filter(is_active=True):
                pkg.delete()

        # Propaga al unit packaging cuando cambió algo relevante. Sin esto,
        # editar el Product (nombre, precio, etc.) dejaba el unit_pkg con
        # datos viejos y el cliente tenía que repetir la edición ahí.
        if update_fields is None or any(
            f in self._UNIT_PKG_SYNC_FIELDS for f in update_fields
        ):
            self._sync_unit_packaging()

    def _sync_unit_packaging(self):
        """Propaga name/precios/barcode del Product al unit packaging activo.

        El unit packaging duplica datos del Product (name, sale_price,
        purchase_price, barcode) porque el sistema modela una jerarquía
        Unit/Display/Bulk con FKs separadas. Los display/bulk tienen vida
        propia (precios diferentes por nivel) y NO se tocan acá.

        Reglas:
        - name y precios se sobrescriben siempre que difieran.
        - barcode sólo se llena si el unit_pkg no tiene uno propio
          (preserva un EAN escaneado distinto al del Product).
        """
        if not self.pk:
            return

        unit_pkg = self.packagings.filter(
            packaging_type='unit', is_active=True
        ).first()
        if not unit_pkg:
            return

        update_fields = []
        if unit_pkg.name != self.name:
            unit_pkg.name = self.name
            update_fields.append('name')
        if unit_pkg.sale_price != self.sale_price:
            unit_pkg.sale_price = self.sale_price
            update_fields.append('sale_price')

        new_purchase = self.cost_price or self.purchase_price or Decimal('0')
        if unit_pkg.purchase_price != new_purchase:
            unit_pkg.purchase_price = new_purchase
            update_fields.append('purchase_price')

        # Barcode: rellena si vacío, no pisa un EAN ya escaneado en el unit.
        if not unit_pkg.barcode and self.barcode:
            unit_pkg.barcode = self.barcode
            update_fields.append('barcode')

        if update_fields:
            unit_pkg.save(update_fields=update_fields)

    def delete(self, using=None, keep_parents=False, hard=False):
        """Soft-delete por defecto: marca is_active=False y libera el barcode.

        El constraint unique=True en barcode dejaba el código atrapado en la
        DB tras un "borrado" lógico, impidiendo recategorizar o re-cargar el
        mismo producto. Apendeamos `_deleted_{pk}` al valor original para
        liberarlo, conservando rastro auditable. Pasar hard=True ejecuta el
        DELETE real (cascadea FKs).
        """
        if hard:
            return super().delete(using=using, keep_parents=keep_parents)

        # Cascade: soft-delete active packagings so their barcodes are freed.
        # Without this, a packaging can remain is_active=True with its original
        # barcode after the product is deactivated, blocking reuse of that EAN.
        for pkg in self.packagings.filter(is_active=True):
            pkg.delete()

        update_fields = []
        if self.is_active:
            self.is_active = False
            update_fields.append('is_active')

        new_barcode = _release_barcode(self.barcode, self.pk)
        if new_barcode != self.barcode:
            self.barcode = new_barcode
            update_fields.append('barcode')

        if update_fields:
            self.save(update_fields=update_fields)
        return (1, {self._meta.label: 1})

    def generate_sku(self):
        """Generate a unique SKU."""
        prefix = 'PRD'
        suffix = ''.join(random.choices(string.digits, k=6))
        return f'{prefix}{suffix}'
    
    @property
    def costo_por_gramo(self):
        """Para productos de depósito de caramelera: costo por gramo.
        Usa cost_price (lo que el usuario ingresa en el formulario) con fallback a purchase_price.
        """
        precio = self.cost_price or self.purchase_price
        if self.weight_per_unit_grams and self.weight_per_unit_grams > 0 and precio:
            return (precio / self.weight_per_unit_grams).quantize(Decimal('0.000001'))
        return Decimal('0')

    def price_for_grams(self, gramos):
        """Precio de venta para `gramos` de un producto por peso (is_granel=True).

        `sale_price` es el precio por kilo. `sale_price_250g`/`sale_price_500g`
        son precios directos y opcionales para esos tramos (0 = no cargado, se
        calcula proporcional al precio por kilo). Si hay una oferta cargada
        (`oferta_price_250g`/`oferta_price_500g`, en pesos, 0 = sin oferta), esa
        es la que se cobra en el tramo correspondiente en lugar del precio normal.
        `sale_price_100g` es el precio para compras chicas, menos de 250g —
        normalmente más caro que el proporcional (vender de a poco cuesta más),
        pero es un precio directo como cualquier otro, no está atado a que sea
        mayor: 0 = calcularlo proporcional al precio por kilo (comportamiento
        de siempre).

        Generaliza la regla de tres que ya usaba `Caramelera.calcular_precio`
        (antes con un solo tramo a los 250g) a tres tramos independientes
        (menos de 250g, 250g, 500g). Un tramo de 250g/500g se usa si el peso
        lo alcanza Y el tramo tiene ALGO cargado (precio normal propio y/o
        oferta) — si no tiene nada cargado, no "corta" el cálculo y se sigue
        evaluando el tramo/proporcional siguiente. Dentro de un tramo que sí
        está en uso, la oferta pisa al precio normal propio (o, si ese
        tampoco está cargado, al proporcional al precio por kilo).
        """
        gramos = Decimal(str(gramos))
        precio_100g = self.sale_price / Decimal('10')

        tramo_500_cargado = self.sale_price_500g > 0 or self.oferta_price_500g > 0
        if gramos >= Decimal('500') and tramo_500_cargado:
            normal = self.sale_price_500g if self.sale_price_500g > 0 else precio_100g * 5
            precio_tramo = self.oferta_price_500g if self.oferta_price_500g > 0 else normal
            return (gramos / Decimal('500')) * precio_tramo

        tramo_250_cargado = self.sale_price_250g > 0 or self.oferta_price_250g > 0
        if gramos >= Decimal('250') and tramo_250_cargado:
            normal = self.sale_price_250g if self.sale_price_250g > 0 else precio_100g * Decimal('2.5')
            precio_tramo = self.oferta_price_250g if self.oferta_price_250g > 0 else normal
            return (gramos / Decimal('250')) * precio_tramo

        if gramos < Decimal('250'):
            precio_100g_chico = self.sale_price_100g if self.sale_price_100g > 0 else precio_100g
            return (gramos / Decimal('100')) * precio_100g_chico

        return (gramos / Decimal('100')) * precio_100g

    @property
    def margin_percent(self):
        """Calculate profit margin percentage using weighted average cost."""
        cost = self.cost_price or self.purchase_price
        if cost and cost > 0:
            margin = ((self.sale_price - cost) / cost) * 100
            return round(margin, 2)
        return 0

    @property
    def profit(self):
        """Calculate profit per unit using weighted average cost."""
        cost = self.cost_price or self.purchase_price
        return self.sale_price - cost
    
    @property
    def is_low_stock(self):
        """Check if stock is below minimum."""
        return self.current_stock <= self.min_stock
    
    @property
    def stock_value(self):
        """Calculate total stock value at cost."""
        return self.current_stock * self.cost_price
    
    @property
    def stock_value_sale(self):
        """Calculate total stock value at sale price."""
        return self.current_stock * self.sale_price
    
    @property
    def has_children(self):
        """Check if this product has child products (is a container/package)."""
        return self.child_products.exists()
    
    @property
    def is_child(self):
        """Check if this product is a child of another product."""
        return self.parent_product is not None
    
    def calculate_quantity_for_amount(self, amount):
        """
        Calculate quantity that can be purchased for a given amount.
        Used for bulk products sold by weight.
        Returns: (quantity, actual_total)
        """
        if self.sale_price <= 0:
            return Decimal('0'), Decimal('0')
        
        quantity = Decimal(str(amount)) / self.sale_price
        
        # Round to 3 decimals for weight products
        if self.is_bulk:
            quantity = quantity.quantize(Decimal('0.001'))
        else:
            quantity = quantity.quantize(Decimal('1'))
        
        actual_total = quantity * self.sale_price
        return quantity, actual_total
    
    def get_unit_display(self):
        """Get display string for the unit."""
        if self.is_bulk and self.bulk_unit:
            units = {
                'kg': 'kg',
                'g': 'gr',
                'lt': 'lt',
                'ml': 'ml',
            }
            return units.get(self.bulk_unit, 'unid')
        elif self.unit_of_measure:
            return self.unit_of_measure.abbreviation
        return 'unid'
    
    def convert_to_child_units(self, parent_quantity):
        """
        Convert parent quantity to child units.
        e.g.: 2 boxes of 24 = 48 units
        """
        if self.has_children:
            first_child = self.child_products.first()
            if first_child:
                return parent_quantity * self.units_per_package
        return parent_quantity
    
    def convert_to_parent_units(self, child_quantity):
        """
        Convert child quantity to parent units.
        e.g.: 48 units = 2 boxes of 24
        """
        if self.parent_product and self.parent_product.units_per_package > 0:
            return child_quantity / self.parent_product.units_per_package
        return child_quantity


class StockMovement(models.Model):
    """Stock movement model."""
    
    MOVEMENT_TYPES = [
        ('purchase', 'Compra'),
        ('sale', 'Venta'),
        ('adjustment_in', 'Ajuste Entrada'),
        ('adjustment_out', 'Ajuste Salida'),
        ('transfer_in', 'Transferencia Entrada'),
        ('transfer_out', 'Transferencia Salida'),
        ('return_in', 'Devolución Entrada'),
        ('return_out', 'Devolución Salida'),
    ]
    
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name='stock_movements',
        verbose_name='Producto'
    )
    movement_type = models.CharField(
        'Tipo de Movimiento',
        max_length=20,
        choices=MOVEMENT_TYPES
    )
    quantity = models.DecimalField(
        'Cantidad',
        max_digits=12,
        decimal_places=3
    )
    unit_cost = models.DecimalField(
        'Costo Unitario',
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00')
    )
    stock_before = models.DecimalField(
        'Stock Antes',
        max_digits=12,
        decimal_places=3,
        default=0
    )
    stock_after = models.DecimalField(
        'Stock Después',
        max_digits=12,
        decimal_places=3,
        default=0
    )
    reference = models.CharField(
        'Referencia',
        max_length=100,
        blank=True,
        help_text='Ej: Compra #123, Venta #456'
    )
    reference_id = models.PositiveIntegerField(
        'ID Referencia',
        null=True,
        blank=True
    )
    notes = models.TextField(
        'Notas',
        blank=True
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='stock_movements',
        verbose_name='Creado por'
    )
    created_at = models.DateTimeField(
        'Fecha',
        auto_now_add=True
    )
    excluida_de_perdidas = models.BooleanField(
        'Excluida de pérdidas',
        default=False,
        help_text='Si está marcada, el movimiento no suma en los reportes de pérdidas '
                  '(se usa al "poner pérdidas en cero" tras la carga inicial). '
                  'El historial/kardex de stock no se modifica.'
    )
    
    class Meta:
        verbose_name = 'Movimiento de Stock'
        verbose_name_plural = 'Movimientos de Stock'
        ordering = ['-created_at']
    
    def __str__(self):
        return f'{self.get_movement_type_display()} - {self.product.name} ({self.quantity})'


class StockBatch(models.Model):
    """
    Lote de compra individual para cualquier producto.
    Cada ingreso de stock (compra, ajuste de entrada) puede generar un batch.
    Se consume por FIFO (el más antiguo primero).
    """
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name='batches',
        verbose_name='Producto'
    )
    purchase = models.ForeignKey(
        'purchase.Purchase',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='stock_batches',
        verbose_name='Compra'
    )
    supplier_name = models.CharField(
        'Proveedor',
        max_length=200,
        blank=True,
    )
    quantity_purchased = models.DecimalField(
        'Cantidad Comprada',
        max_digits=12,
        decimal_places=3,
        validators=[MinValueValidator(Decimal('0.001'))]
    )
    quantity_remaining = models.DecimalField(
        'Cantidad Restante',
        max_digits=12,
        decimal_places=3,
        validators=[MinValueValidator(Decimal('0'))]
    )
    purchase_price = models.DecimalField(
        'Costo Unitario',
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0'))]
    )
    purchased_at = models.DateTimeField(
        'Fecha de Compra',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='created_stock_batches',
        verbose_name='Creado por'
    )
    created_at = models.DateTimeField(auto_now_add=True)
    notes = models.TextField('Notas', blank=True)
    expiration_date = models.DateField(
        'Fecha de Vencimiento',
        null=True,
        blank=True,
        help_text='Opcional. Si el producto no vence, dejar en blanco.'
    )

    class Meta:
        verbose_name = 'Lote de Stock'
        verbose_name_plural = 'Lotes de Stock'
        ordering = ['purchased_at', 'created_at']  # FIFO order

    def __str__(self):
        return f'Lote {self.pk} - {self.product.name} ({self.quantity_remaining}/{self.quantity_purchased})'

    @property
    def is_depleted(self):
        return self.quantity_remaining <= 0

    @property
    def total_cost(self):
        return self.quantity_purchased * self.purchase_price

    @property
    def remaining_cost(self):
        """Costo del stock restante en este lote."""
        return self.quantity_remaining * self.purchase_price

    @property
    def unit_cost(self):
        """Alias para compatibilidad con código granel existente."""
        return self.purchase_price

    @unit_cost.setter
    def unit_cost(self, value):
        self.purchase_price = value

    @property
    def margin_if_sold_at_list(self):
        """Margen porcentual si se vendiera al precio de lista del producto."""
        if self.purchase_price and self.purchase_price > 0 and self.product.sale_price:
            return ((self.product.sale_price - self.purchase_price) / self.purchase_price * 100).quantize(Decimal('0.01'))
        return None

    @property
    def profit_per_unit(self):
        """Ganancia por unidad vs precio de venta."""
        if self.purchase_price and self.product.sale_price:
            diff = self.product.sale_price - self.purchase_price
            return diff.quantize(Decimal('0.01')) if diff >= 0 else Decimal('0')
        return Decimal('0')

    @property
    def loss_per_unit(self):
        """Pérdida por unidad vs precio de venta."""
        if self.purchase_price and self.product.sale_price:
            diff = self.purchase_price - self.product.sale_price
            return diff.quantize(Decimal('0.01')) if diff > 0 else Decimal('0')
        return Decimal('0')


class ProductPresentation(models.Model):
    """Product presentation (different packaging).
    # TODO: evaluar consolidación con ProductPackaging tipo 'unit'.
    # Este modelo se usa activamente en services.py (barcode lookup).
    # No eliminar sin migrar esa lógica primero.
    """
    
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name='presentations',
        verbose_name='Producto'
    )
    name = models.CharField(
        'Nombre',
        max_length=100,
        help_text='Ej: Pack x 6, Caja x 12'
    )
    quantity = models.PositiveIntegerField(
        'Cantidad de Unidades',
        validators=[MinValueValidator(1)]
    )
    barcode = models.CharField(
        'Código de Barras',
        max_length=50,
        unique=True,
        blank=True,
        null=True
    )
    sale_price = models.DecimalField(
        'Precio de Venta',
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal('0.01'))]
    )
    is_active = models.BooleanField(
        'Activo',
        default=True
    )
    
    class Meta:
        verbose_name = 'Presentación'
        verbose_name_plural = 'Presentaciones'
        ordering = ['product', 'quantity']
    
    def __str__(self):
        return f'{self.product.name} - {self.name}'
    
    @property
    def unit_price(self):
        """Calculate unit price for this presentation."""
        if self.quantity > 0:
            return self.sale_price / self.quantity
        return Decimal('0.00')


class ProductPackaging(models.Model):
    """
    Modelo jerárquico para empaques de productos.
    Define la relación Unidad → Display → Bulto con códigos de barras anidados.
    """
    
    PACKAGING_TYPES = [
        ('unit', 'Unidad'),
        ('display', 'Display/Paquete'),
        ('bulk', 'Bulto/Caja'),
    ]
    
    product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name='packagings',
        verbose_name='Producto'
    )
    packaging_type = models.CharField(
        'Tipo de Empaque',
        max_length=20,
        choices=PACKAGING_TYPES
    )
    barcode = models.CharField(
        'Código de Barras',
        max_length=50,
        unique=True,
        blank=True,
        null=True,
        help_text='Código de barras para este empaque'
    )
    name = models.CharField(
        'Nombre',
        max_length=100,
        help_text='Ej: Unidad, Display x 12, Bulto x 144'
    )
    
    # Cantidad de unidades base que contiene
    units_quantity = models.PositiveIntegerField(
        'Cantidad de Unidades',
        default=1,
        help_text='Cuántas unidades base contiene este empaque'
    )
    
    # Para displays: cuántas unidades tiene
    # Para bultos: cuántos displays tiene
    units_per_display = models.PositiveIntegerField(
        'Unidades por Display',
        default=1,
        validators=[MinValueValidator(1)],
        help_text='Cuántas unidades contiene cada display'
    )
    displays_per_bulk = models.PositiveIntegerField(
        'Displays por Bulto',
        default=1,
        validators=[MinValueValidator(1)],
        help_text='Cuántos displays contiene cada bulto'
    )
    
    # Precios
    purchase_price = models.DecimalField(
        'Precio de Compra',
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0'))]
    )
    sale_price = models.DecimalField(
        'Precio de Venta',
        max_digits=10,
        decimal_places=2,
        default=Decimal('0.00'),
        validators=[MinValueValidator(Decimal('0'))]
    )
    
    # Configuración de cálculo de ganancia
    calculate_margin_on = models.CharField(
        'Calcular Ganancia Sobre',
        max_length=20,
        choices=PACKAGING_TYPES,
        default='bulk',
        help_text='Sobre qué empaque se calcula el porcentaje de ganancia'
    )
    margin_percent = models.DecimalField(
        'Margen de Ganancia (%)',
        max_digits=8,
        decimal_places=2,
        default=Decimal('30.00'),
        validators=[MinValueValidator(Decimal('0'))]
    )
    
    is_default = models.BooleanField(
        'Empaque por Defecto',
        default=False,
        help_text='Usar por defecto en POS'
    )
    is_active = models.BooleanField(
        'Activo',
        default=True
    )
    
    current_stock = models.DecimalField(
        'Stock Actual',
        max_digits=12,
        decimal_places=3,
        default=0
    )
    min_stock = models.PositiveIntegerField(
        'Stock Mínimo',
        default=0
    )
    
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    
    class Meta:
        verbose_name = 'Empaque de Producto'
        verbose_name_plural = 'Empaques de Productos'
        ordering = ['product', 'packaging_type']
    
    def __str__(self):
        return f'{self.product.name} - {self.get_packaging_type_display()} ({self.name})'
    
    def save(self, *args, **kwargs):
        # Calcular units_quantity automáticamente
        if self.packaging_type == 'unit':
            self.units_quantity = 1
        elif self.packaging_type == 'display':
            self.units_quantity = self.units_per_display
        elif self.packaging_type == 'bulk':
            self.units_quantity = self.units_per_display * self.displays_per_bulk

        # Empty barcode -> None (PostgreSQL unique constraint with NULL).
        if not self.barcode:
            self.barcode = None

        # Empaque inactivo => libera su código (ver Product.save).
        update_fields = kwargs.get('update_fields')
        if not self.is_active and self.pk and self.barcode:
            released = _release_barcode(self.barcode, self.pk)
            if released != self.barcode:
                self.barcode = released
                if update_fields is not None:
                    kwargs['update_fields'] = list(update_fields) + ['barcode']

        super().save(*args, **kwargs)

    def delete(self, using=None, keep_parents=False, hard=False):
        """Soft-delete: libera el barcode aplicando el sufijo `_deleted_{pk}`.

        Resuelve el caso de usuario: cargar un empaque como "Bulto" cuando era
        "Display", soft-deletearlo, y querer crear un nuevo packaging con el
        mismo barcode original. Sin liberación, el unique=True bloquea el alta.
        """
        if hard:
            return super().delete(using=using, keep_parents=keep_parents)

        update_fields = []
        if self.is_active:
            self.is_active = False
            update_fields.append('is_active')

        new_barcode = _release_barcode(self.barcode, self.pk)
        if new_barcode != self.barcode:
            self.barcode = new_barcode
            update_fields.append('barcode')

        if update_fields:
            self.save(update_fields=update_fields)
        return (1, {self._meta.label: 1})

    @property
    def unit_purchase_price(self):
        """Precio de compra por unidad."""
        if self.units_quantity > 0:
            return self.purchase_price / self.units_quantity
        return Decimal('0.00')
    
    @property
    def unit_sale_price(self):
        """Precio de venta por unidad."""
        if self.units_quantity > 0:
            return self.sale_price / self.units_quantity
        return Decimal('0.00')
    
    @property
    def display_purchase_price(self):
        """Precio de compra por display."""
        if self.packaging_type == 'bulk' and self.displays_per_bulk > 0:
            return self.purchase_price / self.displays_per_bulk
        elif self.packaging_type == 'display':
            return self.purchase_price
        return self.purchase_price
    
    @property
    def display_sale_price(self):
        """Precio de venta por display."""
        if self.packaging_type == 'bulk' and self.displays_per_bulk > 0:
            return self.sale_price / self.displays_per_bulk
        elif self.packaging_type == 'display':
            return self.sale_price
        return self.sale_price
    
    def calculate_total_units(self, quantity):
        """Calcula el total de unidades base."""
        return quantity * self.units_quantity
    
    def calculate_displays(self, quantity):
        """Calcula cantidad de displays (para bultos)."""
        if self.packaging_type == 'bulk':
            return quantity * self.displays_per_bulk
        return 0
    
    def calculate_prices_from_margin(self):
        """
        Calcula los precios de venta basado en el margen configurado.
        Retorna dict con precios por unidad, display y bulto.
        """
        if self.purchase_price <= 0:
            return None
        
        margin_multiplier = 1 + (self.margin_percent / 100)
        
        # Precio de venta del bulto
        bulk_sale = self.purchase_price * margin_multiplier
        
        # Calcular precios derivados
        unit_purchase = self.purchase_price / self.units_quantity if self.units_quantity > 0 else Decimal('0')
        unit_sale = bulk_sale / self.units_quantity if self.units_quantity > 0 else Decimal('0')
        
        display_purchase = self.purchase_price / self.displays_per_bulk if self.displays_per_bulk > 0 else Decimal('0')
        display_sale = bulk_sale / self.displays_per_bulk if self.displays_per_bulk > 0 else Decimal('0')
        
        return {
            'unit_purchase': unit_purchase.quantize(Decimal('0.01')),
            'unit_sale': unit_sale.quantize(Decimal('0.01')),
            'display_purchase': display_purchase.quantize(Decimal('0.01')),
            'display_sale': display_sale.quantize(Decimal('0.01')),
            'bulk_purchase': self.purchase_price,
            'bulk_sale': bulk_sale.quantize(Decimal('0.01')),
            'profit_per_unit': (unit_sale - unit_purchase).quantize(Decimal('0.01')),
            'profit_per_display': (display_sale - display_purchase).quantize(Decimal('0.01')),
            'profit_per_bulk': (bulk_sale - self.purchase_price).quantize(Decimal('0.01')),
        }

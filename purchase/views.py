"""
Purchase Views
"""
import json
from django.shortcuts import render, redirect, get_object_or_404
from django.urls import reverse
from django.contrib.auth.decorators import login_required
from django.contrib import messages
from django.http import JsonResponse
from django.db.models import Q, Sum
from django.db import transaction
from django.utils import timezone
import math
from decimal import Decimal, InvalidOperation

from decorators.decorators import group_required
from .models import Supplier, SupplierProduct, Purchase, PurchaseItem
from .forms import SupplierForm, PurchaseForm, PurchaseItemFormSet
from stocks.models import Product, ProductPackaging, StockBatch
from stocks.services import StockManagementService
from expenses.models import Expense, ExpenseCategory


@login_required
@group_required(['Admin'])
def supplier_list(request):
    """List all suppliers."""
    suppliers = Supplier.objects.filter(is_active=True)
    
    search = request.GET.get('search', '')
    if search:
        suppliers = suppliers.filter(
            Q(name__icontains=search) |
            Q(contact_name__icontains=search) |
            Q(cuit__icontains=search)
        )
    
    context = {
        'suppliers': suppliers,
        'search': search,
    }
    return render(request, 'purchase/supplier_list.html', context)


@login_required
@group_required(['Admin'])
def supplier_create(request):
    """Create a new supplier."""
    if request.method == 'POST':
        form = SupplierForm(request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, 'Proveedor creado exitosamente.')
            return redirect('purchase:supplier_list')
    else:
        form = SupplierForm()
    
    context = {'form': form, 'title': 'Nuevo Proveedor'}
    return render(request, 'purchase/supplier_form.html', context)


@login_required
@group_required(['Admin'])
def supplier_edit(request, pk):
    """Edit a supplier."""
    supplier = get_object_or_404(Supplier, pk=pk)
    
    if request.method == 'POST':
        form = SupplierForm(request.POST, instance=supplier)
        if form.is_valid():
            form.save()
            messages.success(request, 'Proveedor actualizado exitosamente.')
            return redirect('purchase:supplier_list')
    else:
        form = SupplierForm(instance=supplier)
    
    context = {
        'form': form,
        'supplier': supplier,
        'title': f'Editar {supplier.name}'
    }
    return render(request, 'purchase/supplier_form.html', context)


@login_required
@group_required(['Admin'])
def supplier_delete(request, pk):
    """Delete a supplier."""
    supplier = get_object_or_404(Supplier, pk=pk)
    
    if request.method == 'POST':
        supplier.is_active = False
        supplier.save()
        messages.success(request, 'Proveedor eliminado exitosamente.')
        return redirect('purchase:supplier_list')
    
    context = {'supplier': supplier}
    return render(request, 'purchase/supplier_confirm_delete.html', context)


@login_required
@group_required(['Admin'])
def supplier_products(request, pk):
    """Checklist de los productos que se le compran a un proveedor (con su precio de compra)."""
    supplier = get_object_or_404(Supplier, pk=pk)
    products = list(
        Product.objects.filter(is_active=True).select_related('category').order_by('name')
    )

    if request.method == 'POST':
        selected_ids = {int(v) for v in request.POST.getlist('selected') if v.isdigit()}
        existing = {link.product_id: link for link in supplier.supplier_products.all()}
        added = removed = 0
        added_names = []
        # Productos que estaban tildados cuando se abrió la página. Solo se quitan los que
        # ella destildó: así una página vieja (otra pestaña, el navegador que restaura
        # tildes) no borra productos que se agregaron después.
        initial_ids = None
        if request.POST.get('loaded') == '1':
            initial_ids = {int(v) for v in request.POST.getlist('initial') if v.isdigit()}

        with transaction.atomic():
            for product in products:
                link = existing.get(product.pk)
                if product.pk not in selected_ids:
                    if initial_ids is not None and product.pk not in initial_ids:
                        continue
                    if link:
                        link.delete()
                        removed += 1
                    continue

                raw = request.POST.get(f'cost_{product.pk}', '').strip().replace(',', '.')
                try:
                    cost = max(Decimal(raw), Decimal('0')) if raw else None
                except InvalidOperation:
                    cost = None

                if link:
                    # Sin precio cargado se conserva el que ya tenía.
                    if cost is not None and cost != link.cost_price:
                        link.cost_price = cost
                        link.save(update_fields=['cost_price'])
                else:
                    SupplierProduct.objects.create(
                        supplier=supplier,
                        product=product,
                        cost_price=cost if cost is not None else (product.cost_price or product.purchase_price),
                    )
                    added += 1
                    added_names.append(product.name)

        detalle = ''
        if added_names:
            detalle = ' Agregados: ' + ', '.join(added_names[:5]) + ('…' if len(added_names) > 5 else '') + '.'
        messages.success(
            request,
            f'Catálogo de {supplier.name} guardado: {len(selected_ids)} productos'
            f' ({added} agregados, {removed} quitados).' + detalle
        )
        # Vuelve mostrando solo los marcados, así se ve de una qué quedó guardado.
        return redirect(reverse('purchase:supplier_products', args=[supplier.pk]) + '?marcados=1')

    links = {link.product_id: link for link in supplier.supplier_products.all()}
    rows = []
    for product in products:
        link = links.get(product.pk)
        stock = product.current_stock.normalize()
        rows.append({
            'product': product,
            'checked': link is not None,
            'inactive': link is not None and not link.is_active,
            'cost': link.cost_price if link else (product.cost_price or product.purchase_price),
            'stock_text': f'{stock:f}'.replace('.', ',') + (' kg' if product.is_granel else ''),
            'low': product.current_stock <= product.min_stock,
        })

    context = {
        'supplier': supplier,
        'rows': rows,
        'selected_count': len(links),
        'categories': sorted({p.category.name for p in products if p.category_id}),
    }
    return render(request, 'purchase/supplier_products.html', context)


@login_required
@group_required(['Admin'])
def supplier_product_remove(request, pk, link_pk):
    """Remove a product from a supplier's catalog."""
    supplier = get_object_or_404(Supplier, pk=pk)
    link = get_object_or_404(SupplierProduct, pk=link_pk, supplier=supplier)

    if request.method == 'POST':
        link.delete()
        messages.success(request, f'"{link.product.name}" fue quitado del catálogo de {supplier.name}.')

    return redirect('purchase:supplier_products', pk=supplier.pk)


def _low_stock_suggestions_for_supplier(supplier):
    """Returns a list of dicts with the products of this supplier that are at/below min stock."""
    suggestions = []
    links = supplier.supplier_products.filter(
        is_active=True, product__is_active=True
    ).select_related('product')

    for link in links:
        product = link.product
        if product.current_stock <= product.min_stock:
            shortfall = product.min_stock - product.current_stock
            if link.por_peso:
                # La orden se hace en kilos, de a medio kilo, y como mínimo 1 kg.
                # Stock y mínimo ya están directo en kilos.
                medios_kilos = math.ceil(Decimal(shortfall) / Decimal('0.5')) if shortfall > 0 else 0
                min_kilos = Decimal(product.min_stock)
                suggested_qty = max(Decimal('1'), Decimal(medios_kilos) / 2)
                suggestions.append({
                    'link': link,
                    'product': product,
                    'suggested_qty': suggested_qty,
                    'por_peso': True,
                    'qty_texto': f'{suggested_qty.normalize():f}'.replace('.', ',') + ' kg',
                    'stock_texto': link.stock_texto,
                    'min_texto': f'{min_kilos.normalize():f}'.replace('.', ',') + ' kg',
                })
            else:
                suggested_qty = int(shortfall) if shortfall > 0 else 1
                suggestions.append({
                    'link': link,
                    'product': product,
                    'suggested_qty': max(suggested_qty, 1),
                    'por_peso': False,
                    'qty_texto': str(max(suggested_qty, 1)),
                    'stock_texto': link.stock_texto,
                    'min_texto': str(product.min_stock),
                })
    return suggestions


@login_required
@group_required(['Admin'])
def purchase_suggested(request):
    """
    Aviso de pedido sugerido: para los proveedores cuyo día de pedido es hoy,
    lista los productos de su catálogo que están en o por debajo del stock mínimo.
    """
    show_all_days = request.GET.get('all') == '1'
    today_code = Supplier.weekday_code(timezone.localdate())

    suppliers_qs = Supplier.objects.filter(is_active=True).prefetch_related('supplier_products__product')
    if not show_all_days:
        suppliers_qs = suppliers_qs.filter(order_days__contains=today_code)

    groups = []
    for supplier in suppliers_qs.order_by('name'):
        suggestions = _low_stock_suggestions_for_supplier(supplier)
        if suggestions:
            groups.append({'supplier': supplier, 'suggestions': suggestions})

    context = {
        'groups': groups,
        'show_all_days': show_all_days,
        'today_label': dict(Supplier.WEEKDAY_CHOICES).get(today_code, ''),
    }
    return render(request, 'purchase/purchase_suggested.html', context)


@login_required
@group_required(['Admin'])
def purchase_suggested_generate(request, supplier_id):
    """Generates a draft Purchase pre-filled with the supplier's low-stock products."""
    supplier = get_object_or_404(Supplier, pk=supplier_id, is_active=True)

    if request.method != 'POST':
        return redirect('purchase:purchase_suggested')

    suggestions = _low_stock_suggestions_for_supplier(supplier)
    if not suggestions:
        messages.info(request, f'{supplier.name} no tiene productos con stock bajo en este momento.')
        return redirect('purchase:purchase_suggested')

    with transaction.atomic():
        today = timezone.localtime().strftime('%Y%m%d')
        count = Purchase.objects.filter(order_number__startswith=f'OC-{today}').count() + 1

        purchase = Purchase.objects.create(
            supplier=supplier,
            order_number=f'OC-{today}-{count:04d}',
            order_date=timezone.localdate(),
            notes='Generada automáticamente por bajo stock (pedido sugerido).',
            created_by=request.user,
        )

        subtotal = Decimal('0')
        for item in suggestions:
            product = item['product']
            qty = item['suggested_qty']
            unit_cost = item['link'].cost_price if item['link'].cost_price > 0 else (product.purchase_price or Decimal('0.01'))
            if unit_cost <= 0:
                unit_cost = Decimal('0.01')
            item_subtotal = unit_cost * qty
            PurchaseItem.objects.create(
                purchase=purchase,
                product=product,
                quantity=qty,
                unit_cost=unit_cost,
                subtotal=item_subtotal,
            )
            subtotal += item_subtotal

        purchase.subtotal = subtotal
        purchase.total = subtotal
        purchase.save()

    messages.success(
        request,
        f'Orden {purchase.order_number} generada como borrador con {len(suggestions)} producto(s) de {supplier.name}. Revisala antes de confirmarla.'
    )
    return redirect('purchase:purchase_edit', pk=purchase.pk)


@login_required
@group_required(['Admin'])
def purchase_list(request):
    """List all purchases."""
    purchases = Purchase.objects.select_related('supplier', 'created_by').all()

    status = request.GET.get('status', '')
    if status:
        purchases = purchases.filter(status=status)

    supplier_id = request.GET.get('supplier', '')
    if supplier_id:
        purchases = purchases.filter(supplier_id=supplier_id)

    date_from = request.GET.get('date_from', '')
    if date_from:
        purchases = purchases.filter(order_date__gte=date_from)

    date_to = request.GET.get('date_to', '')
    if date_to:
        purchases = purchases.filter(order_date__lte=date_to)

    search = request.GET.get('search', '')
    if search:
        purchases = purchases.filter(
            Q(order_number__icontains=search) |
            Q(supplier__name__icontains=search)
        )

    total = purchases.aggregate(total=Sum('total'))['total'] or 0

    today_code = Supplier.weekday_code(timezone.localdate())
    suggested_today_count = 0
    for supplier in Supplier.objects.filter(is_active=True, order_days__contains=today_code).prefetch_related('supplier_products__product'):
        if _low_stock_suggestions_for_supplier(supplier):
            suggested_today_count += 1

    context = {
        'purchases': purchases,
        'status': status,
        'search': search,
        'status_choices': Purchase.STATUS_CHOICES,
        'suppliers': Supplier.objects.filter(is_active=True).order_by('name'),
        'supplier': supplier_id,
        'date_from': date_from,
        'date_to': date_to,
        'total': total,
        'suggested_today_count': suggested_today_count,
    }
    return render(request, 'purchase/purchase_list.html', context)


@login_required
@group_required(['Admin'])
def purchase_create(request):
    """Create a new purchase order with items in one step (JSON POST)."""
    if request.method == 'POST':
        # Accept both JSON (fetch) and form POST (hidden field)
        content_type = request.content_type or ''
        if 'application/json' in content_type:
            try:
                data = json.loads(request.body)
            except (json.JSONDecodeError, AttributeError):
                return JsonResponse({'error': 'JSON inválido'}, status=400)
        else:
            raw = request.POST.get('order_data', '')
            try:
                data = json.loads(raw)
            except (json.JSONDecodeError, ValueError):
                messages.error(request, 'Error procesando el formulario.')
                return redirect('purchase:purchase_create')

        supplier_id = data.get('supplier_id')
        order_date = data.get('order_date') or None
        tax_percent = Decimal(str(data.get('tax_percent', '0')))
        notes = data.get('notes', '')
        items = data.get('items', [])

        error = None
        if not supplier_id:
            error = 'Seleccioná un proveedor.'
        elif not items:
            error = 'Agregá al menos un producto.'

        if error:
            if 'application/json' in content_type:
                return JsonResponse({'error': error}, status=400)
            messages.error(request, error)
            return redirect('purchase:purchase_create')

        try:
            with transaction.atomic():
                today = timezone.localtime().strftime('%Y%m%d')
                count = Purchase.objects.filter(
                    order_number__startswith=f'OC-{today}'
                ).count() + 1

                purchase = Purchase.objects.create(
                    supplier_id=supplier_id,
                    order_number=f'OC-{today}-{count:04d}',
                    order_date=order_date,
                    tax_percent=tax_percent,
                    notes=notes,
                    created_by=request.user,
                )

                subtotal = Decimal('0')
                for row in items:
                    product_id = row.get('product_id')
                    packaging_id = row.get('packaging_id') or None
                    try:
                        quantity = Decimal(str(row.get('quantity', 0)).replace(',', '.'))
                    except InvalidOperation:
                        raise ValueError('La cantidad tiene que ser un número.')
                    unit_cost = Decimal(str(row.get('unit_cost', '0')))
                    sale_price_val = row.get('sale_price')
                    sale_price = Decimal(str(sale_price_val)) if sale_price_val else None

                    if not product_id or quantity <= 0 or unit_cost <= 0:
                        raise ValueError(f'Datos inválidos: producto={product_id} qty={quantity} cost={unit_cost}')

                    row_product = Product.objects.filter(pk=product_id, is_active=True).first()
                    if row_product is None:
                        raise ValueError(f'Producto con id={product_id} no existe o está inactivo.')

                    if row_product.is_granel:
                        # Por peso (sistema viejo o nuevo): la cantidad son
                        # kilos y el costo es por kilo, sin empaques.
                        packaging_id = None
                    elif quantity != quantity.to_integral_value():
                        raise ValueError(
                            f'"{row_product.name}" se compra por unidad: la cantidad tiene que ser un número entero.'
                        )

                    if packaging_id:
                        pkg_ok = ProductPackaging.objects.filter(
                            pk=packaging_id, product_id=product_id, is_active=True
                        ).exists()
                        if not pkg_ok:
                            raise ValueError(f'Empaque {packaging_id} no corresponde al producto {product_id}.')

                    item_subtotal = unit_cost * quantity
                    PurchaseItem.objects.create(
                        purchase=purchase,
                        product_id=product_id,
                        packaging_id=packaging_id,
                        quantity=quantity,
                        unit_cost=unit_cost,
                        sale_price=sale_price,
                        subtotal=item_subtotal,
                    )
                    subtotal += item_subtotal

                tax_amount = (subtotal * tax_percent / 100).quantize(Decimal('0.01'))
                purchase.subtotal = subtotal
                purchase.tax = tax_amount
                purchase.total = subtotal + tax_amount
                purchase.save()

        except Exception as e:
            if 'application/json' in content_type:
                return JsonResponse({'error': str(e)}, status=400)
            messages.error(request, str(e))
            return redirect('purchase:purchase_create')

        if 'application/json' in content_type:
            return JsonResponse({'success': True, 'pk': purchase.pk, 'order_number': purchase.order_number})

        messages.success(request, f'Orden {purchase.order_number} creada exitosamente.')
        return redirect('purchase:purchase_list')

    # GET: render form
    suppliers = Supplier.objects.filter(is_active=True).order_by('name')
    return render(request, 'purchase/purchase_form.html', {
        'suppliers': suppliers,
        'title': 'Nueva Orden de Compra',
    })


@login_required
@group_required(['Admin'])
def purchase_edit(request, pk):
    """Edit a purchase order."""
    purchase = get_object_or_404(Purchase, pk=pk)
    
    if request.method == 'POST':
        form = PurchaseForm(request.POST, instance=purchase)
        formset = PurchaseItemFormSet(request.POST, instance=purchase)
        
        if form.is_valid() and formset.is_valid():
            form.save()
            formset.save()

            # Recalculate totals using tax_percent
            purchase.refresh_from_db()
            purchase.subtotal = sum(item.subtotal for item in purchase.items.all())
            purchase.tax = (purchase.subtotal * purchase.tax_percent / 100).quantize(Decimal('0.01'))
            purchase.total = purchase.subtotal + purchase.tax
            purchase.save()
            
            messages.success(request, 'Orden de compra actualizada.')
            return redirect('purchase:purchase_list')
    else:
        form = PurchaseForm(instance=purchase)
        formset = PurchaseItemFormSet(instance=purchase)
    
    context = {
        'form': form,
        'formset': formset,
        'purchase': purchase,
        'title': f'Editar {purchase.order_number}'
    }
    return render(request, 'purchase/purchase_edit.html', context)


@login_required
@group_required(['Admin'])
def purchase_receive(request, pk):
    """Receive a purchase order and update stock."""
    purchase = get_object_or_404(Purchase, pk=pk)
    
    if purchase.status == 'received':
        messages.warning(request, 'Esta orden ya fue recibida.')
        return redirect('purchase:purchase_list')
    
    if request.method == 'POST':
        with transaction.atomic():
            for item in purchase.items.select_related('product').all():
                # Convertir cantidad y costo a unidades base si se compró por
                # bulto/display/unidad. Si el item no tiene packaging, se asume
                # que quantity ya está en unidades base (retrocompatibilidad).
                if item.packaging and item.packaging.units_quantity > 0:
                    units_per_pkg = Decimal(str(item.packaging.units_quantity))
                    base_qty = Decimal(str(item.quantity)) * units_per_pkg
                    unit_cost_base = (item.unit_cost / units_per_pkg).quantize(Decimal('0.0001'))
                    ref_detail = f'{item.packaging.name} x{item.quantity}'
                else:
                    base_qty = Decimal(str(item.quantity))
                    unit_cost_base = item.unit_cost
                    ref_detail = f'unidades x{item.quantity}'

                # Update stock and weighted average cost (cascadea a packagings)
                StockManagementService.add_stock(
                    product=item.product,
                    quantity=base_qty,
                    cost=unit_cost_base,
                    user=request.user,
                    notes=f'Recepción {purchase.order_number} ({ref_detail})',
                    reference=purchase.order_number
                )

                # Create stock batch for FIFO tracking (en unidades base, costo base)
                from datetime import datetime
                from django.utils.dateparse import parse_date
                batch_date = (
                    datetime.combine(purchase.received_date, datetime.min.time())
                    if purchase.received_date else timezone.now()
                )
                expiration_date = parse_date(
                    request.POST.get(f'expiration_date_{item.id}', '').strip()
                ) or None
                StockBatch.objects.create(
                    product=item.product,
                    purchase=purchase,
                    supplier_name=purchase.supplier.name,
                    quantity_purchased=base_qty,
                    quantity_remaining=base_qty,
                    purchase_price=unit_cost_base,
                    purchased_at=batch_date,
                    created_by=request.user,
                    notes=f'OC {purchase.order_number} ({ref_detail})',
                    expiration_date=expiration_date,
                )

                # Update sale_price si se especificó. El precio del item se
                # corresponde con el nivel elegido: si el comprador cargó un
                # display, item.sale_price es el precio de venta de un display,
                # NO el precio unitario. Escribirlo en product.sale_price haría
                # que cada unidad cobrara al precio del display (bug reportado).
                if item.sale_price:
                    if item.packaging and item.packaging.packaging_type != 'unit':
                        # display/bulk → solo actualizar el nivel correspondiente;
                        # el precio unitario queda como estaba.
                        item.packaging.sale_price = item.sale_price
                        item.packaging.save(update_fields=['sale_price'])
                    else:
                        # Sin packaging o packaging unit → actualizar product
                        # (y el packaging unit, si existe, para que el invariante
                        # product.sale_price == unit_pkg.sale_price se preserve).
                        item.product.sale_price = item.sale_price
                        item.product.save(update_fields=['sale_price'])
                        if item.packaging and item.packaging.packaging_type == 'unit':
                            item.packaging.sale_price = item.sale_price
                            item.packaging.save(update_fields=['sale_price'])

                item.received_quantity = item.quantity
                item.save()

            purchase.status = 'received'
            purchase.received_date = timezone.localdate()
            purchase.save()

            # Crear gasto automático en categoría Proveedores
            proveedores_cat, _ = ExpenseCategory.objects.get_or_create(
                name='Proveedores',
                defaults={
                    'description': 'Pagos a proveedores por compras de mercadería',
                    'color': '#7134B6',
                },
            )
            Expense.objects.create(
                category=proveedores_cat,
                description=f'Compra {purchase.supplier.name} — {purchase.order_number}',
                amount=purchase.total,
                expense_date=purchase.received_date,
                payment_method='transfer',
                receipt_number=purchase.order_number,
                supplier=purchase.supplier,
                notes=f'Recepción automática de orden {purchase.order_number}',
                created_by=request.user,
            )

        messages.success(request, 'Compra recibida, stock, lotes y gasto actualizados.')
        return redirect('purchase:purchase_list')
    
    context = {'purchase': purchase}
    return render(request, 'purchase/purchase_receive.html', context)


@login_required
@group_required(['Admin'])
def purchase_cancel(request, pk):
    """Cancel a purchase order."""
    purchase = get_object_or_404(Purchase, pk=pk)
    
    if purchase.status == 'received':
        messages.error(request, 'No se puede cancelar una orden ya recibida.')
        return redirect('purchase:purchase_list')

    if purchase.status == 'cancelled':
        messages.warning(request, 'Esta orden ya fue cancelada.')
        return redirect('purchase:purchase_list')

    if request.method == 'POST':
        purchase.status = 'cancelled'
        purchase.save()
        messages.success(request, 'Orden de compra cancelada.')
        return redirect('purchase:purchase_list')
    
    context = {'purchase': purchase}
    return render(request, 'purchase/purchase_cancel.html', context)


@login_required
@group_required(['Admin'])
def purchase_detail(request, pk):
    """View purchase order details."""
    purchase = get_object_or_404(Purchase, pk=pk)
    context = {
        'purchase': purchase,
        'items': purchase.items.select_related('product').all(),
    }
    return render(request, 'purchase/purchase_detail.html', context)


# API Views
def _normalizar(texto):
    """Minúsculas y sin tildes, para que "jamon" encuentre "Jamón" (igual que el POS)."""
    import unicodedata
    if not texto:
        return ''
    return ''.join(
        c for c in unicodedata.normalize('NFKD', texto) if not unicodedata.combining(c)
    ).lower()


def _buscar_por_texto(query, limite):
    """Nombre/sku/código que contengan el texto, sin distinguir tildes ni mayúsculas."""
    encontrados = list(Product.objects.filter(
        Q(name__icontains=query) | Q(barcode__icontains=query) | Q(sku__icontains=query),
        is_active=True,
    )[:limite])
    if len(encontrados) < limite:
        vistos = {p.id for p in encontrados}
        buscado = _normalizar(query)
        for p in Product.objects.filter(is_active=True).order_by('name').iterator():
            if p.id in vistos:
                continue
            if buscado in _normalizar(p.name):
                encontrados.append(p)
                if len(encontrados) >= limite:
                    break
    return encontrados


def _serialize_packaging(pkg):
    """Serializa un ProductPackaging para el selector de la OC."""
    return {
        'id': pkg.id,
        'type': pkg.packaging_type,
        'type_display': pkg.get_packaging_type_display(),
        'name': pkg.name,
        'barcode': pkg.barcode or '',
        'units_quantity': pkg.units_quantity,
        'purchase_price': str(pkg.purchase_price or 0),
        'sale_price': str(pkg.sale_price or 0),
    }


def _serialize_product(p, matched_packaging=None):
    """Serializa un Product con sus empaques activos."""
    if p.is_granel:
        # Por peso: costo y precio se muestran por KILO, directo del
        # producto, y no hay empaques.
        return {
            'id': p.id,
            'name': p.name,
            'barcode': p.barcode or '',
            'cost_price': str(p.cost_price),
            'sale_price': str(p.sale_price),
            'margin_percent': str(p.margin_percent),
            'packagings': [],
            'matched_packaging_id': None,
            'by_weight': True,
        }
    pkgs = [
        _serialize_packaging(pk)
        for pk in p.packagings.filter(is_active=True).order_by('-units_quantity')
    ]
    return {
        'id': p.id,
        'name': p.name,
        'barcode': p.barcode or '',
        'cost_price': str(p.cost_price),
        'sale_price': str(p.sale_price),
        'margin_percent': str(p.margin_percent),
        'packagings': pkgs,
        'matched_packaging_id': matched_packaging.id if matched_packaging else None,
        'by_weight': False,
    }


def _resolve_legacy_duplicate(p):
    """Si el Product p tiene un barcode que coincide con un ProductPackaging
    activo de OTRO producto, devuelve (parent_product, packaging) para
    redirigir al producto "correcto" con el empaque detectado.
    Esto previene que Products legacy "fantasma" (mismo barcode que un display
    ya existente) aparezcan sin empaques en el selector."""
    if not p.barcode:
        return None
    pkg = ProductPackaging.objects.select_related('product').filter(
        barcode=p.barcode, is_active=True, product__is_active=True
    ).exclude(product=p).first()
    return (pkg.product, pkg) if pkg else None


def _dedup_results(products):
    """Serializa la lista de products aplicando deduplicación legacy."""
    seen_ids = set()
    results = []
    for p in products:
        resolved = _resolve_legacy_duplicate(p)
        if resolved:
            parent, pkg = resolved
            if parent.id in seen_ids:
                continue
            seen_ids.add(parent.id)
            results.append(_serialize_product(parent, matched_packaging=pkg))
        else:
            if p.id in seen_ids:
                continue
            seen_ids.add(p.id)
            results.append(_serialize_product(p))
    return results


@login_required
@group_required(['Admin'])
def api_search_products(request):
    """API de búsqueda de productos para la OC. Soporta:
    - Búsqueda por texto (nombre/sku/barcode).
    - Escaneo de barcode exacto, que también detecta si el código pertenece
      a un ProductPackaging (bulto/display/unidad) y devuelve el empaque
      matcheado en matched_packaging_id.
    Aplica deduplicación de Products legacy que duplican barcode con un
    ProductPackaging activo (redirige al padre con el empaque matcheado).
    """
    query = request.GET.get('q', '')
    is_barcode_scan = request.GET.get('barcode') == '1'

    if len(query) < 2:
        return JsonResponse({'results': []})

    if is_barcode_scan:
        # 1. Match exacto en ProductPackaging.barcode (tiene prioridad sobre
        #    Product.barcode para evitar que un Product legacy con barcode
        #    duplicado gane al empaque real).
        pkg = ProductPackaging.objects.select_related('product').filter(
            barcode=query, is_active=True, product__is_active=True
        ).first()
        if pkg:
            return JsonResponse({'results': [_serialize_product(pkg.product, matched_packaging=pkg)]})
        # 2. Match exacto en Product.barcode
        product = Product.objects.filter(barcode=query, is_active=True).first()
        if product:
            return JsonResponse({'results': [_serialize_product(product)]})
        # 3. EAN-14 → EAN-13: displays y cajas suelen tener un código de 14
        #    dígitos (indicador de empaque + EAN-13 interno). Si no se encontró
        #    con 14 dígitos, probar con los últimos 13.
        if len(query) == 14 and query.isdigit():
            stripped = query[1:]
            pkg = ProductPackaging.objects.select_related('product').filter(
                barcode=stripped, is_active=True, product__is_active=True
            ).first()
            if pkg:
                return JsonResponse({'results': [_serialize_product(pkg.product, matched_packaging=pkg)]})
            product = Product.objects.filter(barcode=stripped, is_active=True).first()
            if product:
                return JsonResponse({'results': [_serialize_product(product)]})
        # 4. Fallback: búsqueda amplia
        products = _buscar_por_texto(query, 10)
    else:
        products = _buscar_por_texto(query, 20)

    return JsonResponse({'results': _dedup_results(products)})

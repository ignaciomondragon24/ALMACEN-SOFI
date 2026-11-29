"""Pedidos de Sofia (28/11): botón Cerrar Turno en el inicio, alta de cajas, stock por peso en kilos."""
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group
from django.test import Client, TestCase
from django.urls import reverse

from cashregister.models import CashRegister, CashShift
from stocks.models import Product

User = get_user_model()


class SofiaPedidosTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        admin_g, _ = Group.objects.get_or_create(name='Admin')
        cls.admin = User.objects.create_user('sofi', password='x')
        cls.admin.groups.add(admin_g)
        cls.reg = CashRegister.objects.create(name='Caja 1', code='CAJA-01', is_active=True)

    def setUp(self):
        self.c = Client()
        self.c.login(username='sofi', password='x')

    def test_inicio_muestra_boton_cerrar_turno(self):
        shift = CashShift.objects.create(cash_register=self.reg, cashier=self.admin, initial_amount=0)
        r = self.c.get(reverse('accounts:dashboard'))
        self.assertContains(r, reverse('cashregister:close_shift', args=[shift.pk]))
        self.assertContains(r, 'Cerrar Turno')

    def test_inicio_sin_turno_no_muestra_cerrar(self):
        r = self.c.get(reverse('accounts:dashboard'))
        self.assertNotContains(r, 'btn-cerrar-turno-inicio')

    def test_crear_caja_sin_codigo_lo_genera(self):
        r = self.c.post(reverse('cashregister:register_create'), {'name': 'Caja de María', 'code': '', 'location': ''})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(CashRegister.objects.filter(name='Caja de María', code='CAJA-02').exists())

    def test_crear_caja_codigo_duplicado_no_rompe(self):
        r = self.c.post(reverse('cashregister:register_create'), {'name': 'Otra', 'code': 'caja-01'})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(CashRegister.objects.count(), 1)

    def test_enlaces_nueva_caja_visibles(self):
        url = reverse('cashregister:register_create')
        self.assertContains(self.c.get(reverse('cashregister:open_shift')), url)
        self.assertContains(self.c.get(reverse('cashregister:shift_list')), url)

    def test_api_pos_devuelve_stock_por_peso_en_kilos(self):
        # El POS (JS) convierte kilos->gramos; la API tiene que mandar KILOS.
        p = Product.objects.create(name='Jamon Araucano Test', sku='JAT1', is_granel=True,
                                   current_stock=Decimal('10'), sale_price=Decimal('1000'))
        r = self.c.get(reverse('pos:api_search') + '?q=Araucano')
        self.assertEqual(r.status_code, 200)
        item = [x for x in r.json()['products'] if x['id'] == p.id]
        self.assertTrue(item)
        self.assertEqual(item[0]['stock'], 10.0)
        self.assertTrue(item[0]['is_granel'])


class PerdidasEnCeroTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from stocks.models import StockMovement
        g, _ = Group.objects.get_or_create(name='Admin')
        cls.admin = User.objects.create_user('sofi2', password='x')
        cls.admin.groups.add(g)
        cg, _ = Group.objects.get_or_create(name='Cashier')
        cls.cajera = User.objects.create_user('caj', password='x')
        cls.cajera.groups.add(cg)
        cls.p = Product.objects.create(name='Queso', sku='Q1', cost_price=Decimal('100'),
                                       sale_price=Decimal('200'), current_stock=Decimal('5'))
        for ref in ('Robo / Pérdida', 'Corrección de Error'):
            StockMovement.objects.create(product=cls.p, movement_type='adjustment_out',
                                         quantity=Decimal('-3'), unit_cost=Decimal('100'), reference=ref)

    def _perdidas(self, c):
        return c.get(reverse('accounts:dashboard')).context['losses_total_amount']

    def test_reset_pone_en_cero_sin_tocar_stock_ni_historial(self):
        from stocks.models import StockMovement
        c = Client(); c.login(username='sofi2', password='x')
        self.assertEqual(self._perdidas(c), Decimal('600'))
        r = c.post(reverse('accounts:reset_losses'))
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self._perdidas(c), Decimal('0'))
        self.assertEqual(StockMovement.objects.count(), 2)
        self.p.refresh_from_db()
        self.assertEqual(self.p.current_stock, Decimal('5'))
        # una pérdida nueva SÍ vuelve a contar
        StockMovement.objects.create(product=self.p, movement_type='adjustment_out',
                                     quantity=Decimal('-1'), unit_cost=Decimal('100'), reference='Merma')
        self.assertEqual(self._perdidas(c), Decimal('100'))

    def test_balance_no_cuenta_lo_excluido(self):
        c = Client(); c.login(username='sofi2', password='x')
        before = c.get(reverse('sales:balance_consolidado')).context['total_losses']
        self.assertEqual(before, Decimal('300'))
        c.post(reverse('accounts:reset_losses'))
        self.assertEqual(c.get(reverse('sales:balance_consolidado')).context['total_losses'], Decimal('0'))

    def test_solo_admin_y_solo_post(self):
        c = Client(); c.login(username='caj', password='x')
        c.post(reverse('accounts:reset_losses'))
        from stocks.models import StockMovement
        self.assertFalse(StockMovement.objects.filter(excluida_de_perdidas=True).exists())
        c2 = Client(); c2.login(username='sofi2', password='x')
        c2.get(reverse('accounts:reset_losses'))
        self.assertFalse(StockMovement.objects.filter(excluida_de_perdidas=True).exists())

    def test_boton_visible_para_admin(self):
        c = Client(); c.login(username='sofi2', password='x')
        self.assertContains(c.get(reverse('accounts:dashboard')), reverse('accounts:reset_losses'))


class PagoSinIntegracionMPTests(TestCase):
    """Sin credenciales de Mercado Pago, el POS cobra MP/Débito/Crédito como métodos comunes."""

    @classmethod
    def setUpTestData(cls):
        from cashregister.models import PaymentMethod
        PaymentMethod.get_default_methods()
        g, _ = Group.objects.get_or_create(name='Admin')
        cls.admin = User.objects.create_user('sofi3', password='x')
        cls.admin.groups.add(g)
        cls.reg = CashRegister.objects.create(name='Caja 1', code='CAJA-01', is_active=True)
        CashShift.objects.create(cash_register=cls.reg, cashier=cls.admin, initial_amount=0)

    def _pos(self):
        c = Client(); c.login(username='sofi3', password='x')
        return c.get(reverse('pos:pos_main'))

    def test_sin_credenciales_flag_false(self):
        r = self._pos()
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'const MP_INTEGRACION = false;')

    def test_con_credenciales_flag_true(self):
        from mercadopago.models import MPCredentials
        MPCredentials.objects.create(name='x', access_token='t', is_active=True)
        self.assertContains(self._pos(), 'const MP_INTEGRACION = true;')

    def test_cobro_con_mercadopago_y_cuenta_dni_registra_pago_comun(self):
        import json
        from cashregister.models import PaymentMethod
        from pos.services import POSService
        from pos.models import POSTransaction
        p = Product.objects.create(name='Queso', sku='QQ1', cost_price=Decimal('100'),
                                   sale_price=Decimal('200'), current_stock=Decimal('5'))
        shift = CashShift.objects.get(cashier=self.admin, status='open')
        PaymentMethod.objects.get_or_create(code='cuenta_dni', defaults={'name': 'Cuenta DNI', 'is_cash': False})
        c = Client(); c.login(username='sofi3', password='x')
        for code in ('mercadopago', 'cuenta_dni'):
            tx = POSService.create_transaction(POSService.get_or_create_session(shift))
            r = c.post(reverse('pos:api_cart_add'), json.dumps(
                {'transaction_id': tx.id, 'product_id': p.pk, 'quantity': 1}), content_type='application/json')
            self.assertEqual(r.status_code, 200, r.content)
            tx.refresh_from_db()
            m = PaymentMethod.objects.get(code=code)
            r = c.post(reverse('pos:api_checkout'), json.dumps(
                {'transaction_id': tx.id, 'payments': [{'method_id': m.id, 'amount': float(tx.total)}]}),
                content_type='application/json')
            self.assertTrue(r.json().get('success'), r.content)
            tx.refresh_from_db()
            self.assertEqual(tx.status, 'completed')
            self.assertEqual(list(tx.payments.values_list('payment_method__code', flat=True)), [code])


class AnularVentaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from cashregister.models import PaymentMethod
        PaymentMethod.get_default_methods()
        cls.cash = PaymentMethod.objects.get(code='cash')
        cls.mp = PaymentMethod.objects.get(code='mercadopago')
        ag, _ = Group.objects.get_or_create(name='Admin')
        cg, _ = Group.objects.get_or_create(name='Cashier')
        cls.admin = User.objects.create_user('sofi4', password='x'); cls.admin.groups.add(ag)
        cls.caj = User.objects.create_user('caj4', password='x'); cls.caj.groups.add(cg)
        cls.reg = CashRegister.objects.create(name='Caja 1', code='CAJA-01', is_active=True)
        cls.shift = CashShift.objects.create(cash_register=cls.reg, cashier=cls.admin, initial_amount=Decimal('1000'))
        cls.p = Product.objects.create(name='Aceite', sku='AC1', cost_price=Decimal('100'),
                                       sale_price=Decimal('200'), current_stock=Decimal('10'))
        cls.g = Product.objects.create(name='Jamon', sku='JM1', is_granel=True, cost_price=Decimal('1000'),
                                       sale_price=Decimal('2000'), current_stock=Decimal('5'))

    def _vender(self, product, qty, method, client=None):
        import json
        from pos.services import POSService
        c = client or self._c()
        tx = POSService.create_transaction(POSService.get_or_create_session(self.shift))
        r = c.post(reverse('pos:api_cart_add'), json.dumps(
            {'transaction_id': tx.id, 'product_id': product.pk, 'quantity': qty}), content_type='application/json')
        self.assertEqual(r.status_code, 200, r.content)
        tx.refresh_from_db()
        r = c.post(reverse('pos:api_checkout'), json.dumps(
            {'transaction_id': tx.id, 'payments': [{'method_id': method.id, 'amount': float(tx.total)}]}),
            content_type='application/json')
        self.assertTrue(r.json().get('success'), r.content)
        tx.refresh_from_db()
        return tx

    def _c(self, user='sofi4'):
        c = Client(); c.login(username=user, password='x'); return c

    def _anular(self, tx, user='sofi4'):
        import json
        return self._c(user).post(reverse('pos:api_transaction_void', args=[tx.id]),
                                  json.dumps({'reason': 'se equivocó'}), content_type='application/json')

    def test_anular_devuelve_stock_y_saca_de_la_caja(self):
        tx = self._vender(self.p, 3, self.mp)
        self.p.refresh_from_db(); self.assertEqual(self.p.current_stock, Decimal('7'))
        self.assertEqual(self.shift.get_non_cash_total(), tx.total)
        r = self._anular(tx)
        self.assertEqual(r.status_code, 200, r.content)
        tx.refresh_from_db(); self.p.refresh_from_db()
        self.assertEqual(tx.status, 'cancelled')
        self.assertEqual(self.p.current_stock, Decimal('10'))
        self.assertEqual(self.shift.get_non_cash_total(), Decimal('0'))
        self.assertEqual(self.shift.get_cash_total(), Decimal('0'))
        self.assertEqual(self.shift.calculate_expected(), Decimal('1000'))

    def test_anular_efectivo_deja_esperado_como_al_inicio(self):
        tx = self._vender(self.p, 2, self.cash)
        self.assertEqual(self.shift.calculate_expected(), Decimal('1000') + tx.total)
        self._anular(tx)
        self.assertEqual(self.shift.calculate_expected(), Decimal('1000'))

    def test_anular_producto_por_peso_devuelve_kilos(self):
        tx = self._vender(self.g, 500, self.mp)   # 500 g
        self.g.refresh_from_db(); self.assertEqual(self.g.current_stock, Decimal('4.5'))
        self._anular(tx)
        self.g.refresh_from_db(); self.assertEqual(self.g.current_stock, Decimal('5'))

    def test_no_se_anula_dos_veces(self):
        tx = self._vender(self.p, 1, self.mp)
        self.assertEqual(self._anular(tx).status_code, 200)
        self.assertEqual(self._anular(tx).status_code, 400)
        self.p.refresh_from_db(); self.assertEqual(self.p.current_stock, Decimal('10'))

    def test_turno_cerrado_no_permite_anular(self):
        tx = self._vender(self.p, 1, self.mp)
        self.shift.close(Decimal('1000'), '')
        self.assertEqual(self._anular(tx).status_code, 400)
        tx.refresh_from_db(); self.assertEqual(tx.status, 'completed')

    def test_cajera_no_puede_anular(self):
        tx = self._vender(self.p, 1, self.mp)
        self.assertEqual(self._anular(tx, 'caj4').status_code, 403)
        tx.refresh_from_db(); self.assertEqual(tx.status, 'completed')

    def test_anulada_sale_del_historial(self):
        tx = self._vender(self.p, 1, self.mp)
        self._anular(tx)
        r = self._c().get(reverse('pos:api_sales_history'))
        self.assertNotIn(tx.id, [t['id'] for t in r.json()['transactions']])


class ValorMercaderiaTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        from stocks.models import ProductCategory
        ag, _ = Group.objects.get_or_create(name='Admin')
        cg, _ = Group.objects.get_or_create(name='Cashier')
        cls.admin = User.objects.create_user('sofi5', password='x'); cls.admin.groups.add(ag)
        cls.caj = User.objects.create_user('caj5', password='x'); cls.caj.groups.add(cg)
        cat = ProductCategory.objects.create(name='Fiambres')
        # 10 x 100 costo / 10 x 200 venta
        Product.objects.create(name='Aceite', sku='A1', category=cat, cost_price=Decimal('100'),
                               sale_price=Decimal('200'), current_stock=Decimal('10'))
        # por peso: 2,5 kg x 8000 costo / 2,5 x 12000 venta
        Product.objects.create(name='Jamon', sku='J1', category=cat, is_granel=True,
                               cost_price=Decimal('8000'), sale_price=Decimal('12000'),
                               current_stock=Decimal('2.5'))
        # no cuentan: sin stock, inactivo, stock negativo
        Product.objects.create(name='Sin stock', sku='S1', cost_price=Decimal('50'), sale_price=Decimal('90'))
        Product.objects.create(name='Inactivo', sku='I1', cost_price=Decimal('50'), sale_price=Decimal('90'),
                               current_stock=Decimal('5'), is_active=False)
        Product.objects.create(name='Negativo', sku='N1', cost_price=Decimal('50'), sale_price=Decimal('90'),
                               current_stock=Decimal('-3'))

    def test_totales_costo_y_venta(self):
        c = Client(); c.login(username='sofi5', password='x')
        r = c.get(reverse('sales:inventory_value'))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context['total_cost'], Decimal('21000'))   # 1000 + 20000
        self.assertEqual(r.context['total_sale'], Decimal('32000'))   # 2000 + 30000
        self.assertEqual(r.context['potential_profit'], Decimal('11000'))
        self.assertEqual(r.context['products_count'], 2)
        self.assertEqual(r.context['by_category'][0]['name'], 'Fiambres')

    def test_solo_admin_y_esta_en_el_menu(self):
        c = Client(); c.login(username='caj5', password='x')
        self.assertEqual(c.get(reverse('sales:inventory_value')).status_code, 403)
        a = Client(); a.login(username='sofi5', password='x')
        self.assertContains(a.get(reverse('accounts:dashboard')), reverse('sales:inventory_value'))

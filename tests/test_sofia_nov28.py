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

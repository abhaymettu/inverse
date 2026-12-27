"""A disposable Django Oscar store. No web process, customer data or checkout."""

from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal as D
from secrets import token_hex
from unittest.mock import patch

import django
import oscar
from django.conf import settings
from oscar import defaults


def boot(path):
    settings.configure(
        **(
            {
                "INSTALLED_APPS": oscar.INSTALLED_APPS + ["sorl.thumbnail"],
                "DATABASES": {
                    "default": {"ENGINE": "django.db.backends.sqlite3", "NAME": str(path)}
                },
                "DEFAULT_AUTO_FIELD": "django.db.models.AutoField",
                "SECRET_KEY": token_hex(32),
                "LANGUAGE_CODE": "en-gb",
                "TIME_ZONE": "UTC",
                "USE_TZ": True,
                "USE_I18N": False,
                "STATIC_URL": "/static/",
                "SITE_ID": 1,
                "TEMPLATES": [
                    {"BACKEND": "django.template.backends.django.DjangoTemplates", "APP_DIRS": True}
                ],
                "HAYSTACK_CONNECTIONS": {
                    "default": {"ENGINE": "haystack.backends.simple_backend.SimpleEngine"}
                },
                "EMAIL_BACKEND": "django.core.mail.backends.locmem.EmailBackend",
            }
            | {k: getattr(defaults, k) for k in dir(defaults) if k.startswith("OSCAR_")}
        )
    )
    django.setup()


@contextmanager
def store_clock(day=12):
    # Keep Django DateTimeField.auto_now and offer eligibility replayable.
    with patch("django.utils.timezone.now", return_value=datetime(2027, 1, day, 10, tzinfo=UTC)):
        yield


SAMPLE_ID = 0x4F534352


@store_clock(day=11)
def seed():
    from django.core.management import call_command
    from django.db import connection
    from oscar.apps.basket.models import Basket
    from oscar.apps.catalogue.models import Product, ProductClass
    from oscar.apps.offer.models import Benefit, Condition, ConditionalOffer, Range
    from oscar.apps.partner.models import Partner, StockRecord
    from oscar.apps.partner.strategy import Selector
    from oscar.apps.shipping.models import OrderAndItemCharges

    call_command("migrate", verbosity=0, interactive=False, skip_checks=True)
    partner = Partner.objects.create(name="Workshop supply")
    category = ProductClass.objects.create(
        name="Workshop packs", track_stock=True, requires_shipping=True
    )
    basket = Basket.objects.create()
    basket.strategy = Selector().strategy()
    items = [
        # Pack code, name, unit price, current quantity, stock available
        ("GUIDE-30", "Preprinted workbooks", "36", 1, 2),
        ("PAD-6", "Sketch pads, half dozen", "18", 3, 3),
        ("PAD-12", "Sketch pads, dozen", "24", 1, 2),
        ("PEN-6", "Marker sets, half dozen", "16", 3, 3),
        ("PEN-12", "Marker sets, dozen", "22", 1, 2),
        ("INK-6", "Ink sets, half dozen", "13", 3, 3),
        ("INK-12", "Ink sets, dozen", "17", 1, 2),
    ]
    products = {}
    for sku, name, price, qty, stock in items:
        product = Product.objects.create(title=name, upc=sku, product_class=category)
        StockRecord.objects.create(
            product=product,
            partner=partner,
            partner_sku=sku,
            price_currency="GBP",
            price=D(price),
            num_in_stock=stock,
        )
        basket.add_product(product, quantity=qty)
        products[sku] = product

    def promo(name, keys, count, off, priority):
        scope = Range.objects.create(name=name)
        for key in keys:
            scope.add_product(products[key])
        threshold = Condition.objects.create(type=Condition.COUNT, range=scope, value=count)
        benefit = Benefit.objects.create(type=Benefit.FIXED, range=scope, value=D(off))
        ConditionalOffer.objects.create(
            name=name,
            offer_type=ConditionalOffer.SITE,
            priority=priority,
            condition=threshold,
            benefit=benefit,
            max_basket_applications=1,
        )

    promo("Small pack rebate", ["PAD-6", "PEN-6", "INK-6"], 8, "21", 20)
    promo("Class packs", ["PAD-12", "PEN-12", "INK-12"], 4, "18", 10)
    OrderAndItemCharges.objects.create(
        name="Workshop freight",
        price_per_order=D(14),
        price_per_item=D("0.75"),
        free_shipping_threshold=D(190),
    )
    with connection.cursor() as cur:
        cur.execute(f"PRAGMA application_id = {SAMPLE_ID}")
    return basket.pk


def basket():
    from oscar.apps.basket.models import Basket
    from oscar.apps.partner.strategy import Selector

    b = Basket.objects.get()
    b.strategy = Selector().strategy()
    return b


def invoice():
    return price(basket())


def price(b):
    from oscar.apps.checkout.calculators import OrderTotalCalculator
    from oscar.apps.offer.applicator import Applicator
    from oscar.apps.shipping.models import OrderAndItemCharges

    Applicator().apply(b)
    postage = OrderAndItemCharges.objects.get().calculate(b)
    total = OrderTotalCalculator().calculate(b, postage)
    return b, postage, total

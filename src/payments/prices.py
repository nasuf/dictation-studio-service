"""What is sold and for how much. An admin can change every price (billing.prices); the ones below are what applies
until then. A change is for new orders: an order, and a subscription's renewals, keep the price they were made with.
The public pages ask for the prices too, and have a copy of the defaults in the website's server/pricing.mjs."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from payments import audit, entitlements, referrals, repository

# A membership includes every AI feature. The AI pack is sold only to lifetime members, whose membership doesn't.
# The lifetime options (a lifetime membership with lifetime AI, and for lifetime members lifetime AI on its own) are
# at an offer price until the end of 2027-02-28 Beijing time, then at the regular price.
LIFETIME_DAYS = 36500
LIFETIME_PLAN = ('Premium', LIFETIME_DAYS)
AI_PACK = 'AI'
RECURRING = {30: 'monthly', 365: 'yearly'}
# A month or a year is paid once, or by a subscription for less. Neither Alipay nor WeChat Pay can renew, so
# subscriptions are in USD only. {list: {(plan, days): (offer price, price after the offer)}}
DEFAULTS = {
    'CNY': {
        ('Premium', 30): ('39.00', '39.00'),
        ('Premium', 365): ('239.00', '239.00'),
        LIFETIME_PLAN: ('499.00', '599.00'),
        (AI_PACK, 30): ('19.00', '19.00'),
        (AI_PACK, 365): ('129.00', '129.00'),
        (AI_PACK, LIFETIME_DAYS): ('259.00', '299.00'),
    },
    'USD': {
        ('Premium', 30): ('6.99', '6.99'),
        ('Premium', 365): ('45.00', '45.00'),
        LIFETIME_PLAN: ('79.00', '99.00'),
        (AI_PACK, 30): ('3.99', '3.99'),
        (AI_PACK, 365): ('25.00', '25.00'),
        (AI_PACK, LIFETIME_DAYS): ('39.00', '49.00'),
    },
    'USD_RENEWING': {
        ('Premium', 30): ('4.99', '4.99'),
        ('Premium', 365): ('32.00', '32.00'),
        (AI_PACK, 30): ('2.49', '2.49'),
        (AI_PACK, 365): ('18.00', '18.00'),
    },
}
# A slip of the keyboard shouldn't sell a year for a cent, or for a fortune
LOWEST, HIGHEST = Decimal('1'), Decimal('9999')
LIFETIME_PROMO_ENDS_MS = int(datetime(2027, 3, 1, tzinfo=timezone(timedelta(hours=8))).timestamp() * 1000)


def sold_to(user_email) -> str | None:
    """'membership', or 'ai_pack' for a lifetime member, or None once their AI is lifetime too."""
    if not entitlements.is_lifetime(repository.get_plan(user_email)):
        return 'membership'
    return None if entitlements.has_lifetime_ai(user_email) else 'ai_pack'


def price_lists() -> dict:
    """DEFAULTS with the admin's prices in their place."""
    lists = {name: dict(products) for name, products in DEFAULTS.items()}
    for row in repository.changed_prices():
        product = (row['plan'], row['duration'])
        if product in lists[row['list']]:
            lists[row['list']][product] = (str(row['offer_price'] or row['price']), str(row['price']))
    return lists


def products_for(user_email, offer, prices) -> list:
    """What this user can buy at the prices of one list: [{plan, duration, price, kind, recurring?, regularPrice?,
    lifetime?, endsAt?, priceAfter?, discount?}]. recurring is 'monthly' or 'yearly' for a subscription, whose
    discount is for the first payment. endsAt and priceAfter are set while a lifetime option is at its offer
    price. With an invite code applied and nothing paid yet (offer), every price is discounted (on top of any offer
    price), and regularPrice is the one without that discount."""
    return priced(sold_to(user_email), offer, prices, price_lists())


def priced(kind, offer, prices, lists) -> list:
    """products_for, for what is already known: sold_to, referrals.offer_for and price_lists."""
    products = _base_products(kind, prices, lists)
    if offer:
        for product in products:
            product['regularPrice'] = product['price']
            discount = referrals.discounted_by_waffo if product.get('recurring') else referrals.discounted
            product['price'] = discount(product['price'], offer['discount'])
            if 'priceAfter' in product:
                product['priceAfter'] = referrals.discounted(product['priceAfter'], offer['discount'])
            product['discount'] = str(offer['discount'])
    return products


def _base_products(kind, prices, lists) -> list:
    if not kind:
        return []
    promo = _now_ms() < LIFETIME_PROMO_ENDS_MS
    products = []
    for (plan, duration), (offer_price, price) in lists[prices].items():
        if (plan == AI_PACK) != (kind == 'ai_pack'):
            continue
        product = {'plan': plan, 'duration': duration, 'price': price, 'kind': kind}
        if prices == 'USD_RENEWING' and duration in RECURRING:
            product['recurring'] = RECURRING[duration]
        if duration == LIFETIME_DAYS:
            product['lifetime'] = True
            if promo and offer_price != price:
                product.update(price=offer_price, endsAt=LIFETIME_PROMO_ENDS_MS, priceAfter=price)
        products.append(product)
    return products


def public_list() -> dict:
    """For the public pages: {offerEndsAt, prices: [{list, plan, duration, price, offerPrice?}]}."""
    return {'offerEndsAt': LIFETIME_PROMO_ENDS_MS, 'prices': [
        {'list': name, 'plan': plan, 'duration': duration, 'price': price,
         **({'offerPrice': offer_price} if duration == LIFETIME_DAYS else {})}
        for name, products in price_lists().items() for (plan, duration), (offer_price, price) in products.items()]}


def admin_list() -> dict:
    """public_list, with who changed a price and when, and what it was to begin with."""
    changed = {(r['list'], r['plan'], r['duration']): r for r in repository.changed_prices()}
    result = public_list()
    for item in result['prices']:
        product = (item['plan'], item['duration'])
        row = changed.get((item['list'], *product), {})
        offer_price, price = DEFAULTS[item['list']][product]
        item.update(defaultPrice=price, updatedAt=row.get('updated_at'), updatedBy=row.get('updated_by'))
        if 'offerPrice' in item:
            item['defaultOfferPrice'] = offer_price
    return result


def _amount(value) -> str:
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or amount != amount.quantize(Decimal('0.01')):
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ValueError("A price is a number with at most two decimals") from None
    if not LOWEST <= amount <= HIGHEST:
        raise ValueError(f"A price is between {LOWEST} and {HIGHEST}")
    return f'{amount:.2f}'


def change(name, plan, duration, price, offer_price, actor) -> dict:
    """Set a price, at once, for new orders. offer_price is for the lifetime plans, and no more than the price."""
    current = price_lists().get(name, {}).get((plan, duration)) if isinstance(name, str) else None
    if not current:
        raise ValueError("Unknown plan")
    price = _amount(price)
    offer_price = _amount(offer_price) if duration == LIFETIME_DAYS else price
    if Decimal(offer_price) > Decimal(price):
        raise ValueError("The offer price can't be higher than the regular price")
    if (offer_price, price) != current:
        repository.set_price(name, plan, duration, price, offer_price if duration == LIFETIME_DAYS else None, actor)
        lifetime = {'offerFrom': current[0], 'offerTo': offer_price} if duration == LIFETIME_DAYS else {}
        audit.record('admin.price', 'admin', actor=actor, list=name, plan=plan, days=duration, priceFrom=current[1],
                     priceTo=price, **lifetime)
    return admin_list()


def _now_ms():
    return int(datetime.now(timezone.utc).timestamp() * 1000)

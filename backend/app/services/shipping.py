"""Server-side fee quotes. Unconfigured rules never become accidental business terms."""
import re
from sqlalchemy import select
from sqlalchemy.orm import load_only
from app.models.store_settings import StoreSettings
from app.config import settings

KARACHI_ALIASES = {
    'karachi',
    'khi',
    'karachi city',
    'karachi sindh',
    'karachi east',
    'karachi west',
    'karachi south',
    'karachi central',
    'korangi',
    'malir',
    'keamari',
}


def is_karachi_city(city: str | None) -> bool:
    """Return True when the customer-provided delivery city resolves to Karachi."""
    if not city:
        return False
    cleaned = re.sub(r'[^a-z0-9\s]+', ' ', city.casefold())
    normalized = ' '.join(cleaned.split())
    if not normalized:
        return False
    if normalized in KARACHI_ALIASES:
        return True
    return normalized.startswith('karachi ') or normalized.endswith(' karachi')


def quote_shipping(db, subtotal_minor, city, province):
    rules = db.scalar(
        select(StoreSettings)
        .options(
            load_only(
                StoreSettings.version,
                StoreSettings.shipping_rules_configured,
                StoreSettings.shipping_coverage_area,
                StoreSettings.karachi_shipping_fee_minor,
                StoreSettings.standard_shipping_fee_minor,
                StoreSettings.free_shipping_threshold_minor,
            )
        )
        .order_by(StoreSettings.version.desc())
        .with_for_update(read=True)
    )
    if not rules or not rules.shipping_rules_configured:
        if not settings.is_production:
            return 0, {'configured': False, 'mode': 'local_sample', 'fee_minor': 0}
        raise ValueError('Delivery rules are awaiting store confirmation. Please contact support.')
    coverage = rules.shipping_coverage_area.strip()
    destinations = {v.strip().casefold() for v in coverage.split(',')}
    if coverage.casefold() != 'all pakistan' and not ({city.casefold(), province.casefold()} & destinations):
        raise ValueError('Delivery is not currently available for this city or province.')
    zone = 'karachi' if is_karachi_city(city) else 'other_cities'
    zone_fee = rules.karachi_shipping_fee_minor if zone == 'karachi' else rules.standard_shipping_fee_minor
    fee = zone_fee
    if rules.free_shipping_threshold_minor is not None and subtotal_minor >= rules.free_shipping_threshold_minor:
        fee = 0
    return fee, {
        'configured': True,
        'version': rules.version,
        'coverage': coverage,
        'zone': zone,
        'karachi_fee_minor': rules.karachi_shipping_fee_minor,
        'other_cities_fee_minor': rules.standard_shipping_fee_minor,
        'flat_fee_minor': zone_fee,
        'free_threshold_minor': rules.free_shipping_threshold_minor,
        'fee_minor': fee,
        'threshold_basis': 'catalog_subtotal_before_discount',
    }

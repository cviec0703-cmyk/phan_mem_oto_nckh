from decimal import Decimal, ROUND_HALF_UP

from django import template

register = template.Library()


@register.filter(name='vnd')
def format_vnd(value: Decimal | int | float | str) -> str:
    rounded = Decimal(str(value)).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
    return format(rounded, ',.0f').replace(',', '.')

"""Управленческие показатели прибыльности для налогового профиля ОСНО.

Не заменяет налоговый учёт компании. Функция требует явного VAT treatment
закупки и возвращает оценку налога на прибыль по конкретной позиции.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN, localcontext
from typing import Optional

D = Decimal
CENT = D("0.01")


@dataclass(frozen=True)
class ProfitabilityResult:
    revenue_ex_vat: Decimal
    output_vat: Decimal
    procurement_cost_for_profit: Decimal
    direct_costs: Decimal
    profit_before_tax: Decimal
    estimated_profit_tax: Decimal
    estimated_net_profit: Decimal
    commercial_margin_percent: Decimal
    estimated_net_profitability_percent: Decimal
    input_vat: Optional[Decimal] = None
    deductible_input_vat: Optional[Decimal] = None
    estimated_vat_balance: Optional[Decimal] = None
    procurement_ex_vat: Optional[Decimal] = None
    supplier_payment: Optional[Decimal] = None
    tax_data_complete: bool = True
    tax_note: str = (
        "Управленческая оценка по товарной позиции; не является налоговой "
        "базой или суммой налога к уплате по организации."
    )


def _decimal(value: Decimal | str | int, field: str) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else D(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError(f"Некорректное значение: {field}") from exc
    if not result.is_finite():
        raise ValueError(f"Некорректное значение: {field}")
    return result


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_EVEN)


def purchase_amounts(procurement, includes_vat, input_rate, recoverable):
    """Unrounded payment, base, VAT, deduction and economic procurement cost."""
    with localcontext() as ctx:
        ctx.prec = 80
        base = procurement / (1 + input_rate) if includes_vat else procurement
        payment = procurement if includes_vat else procurement * (1 + input_rate)
        vat = payment - base
        deductible = vat if recoverable else D("0")
        return payment, base, vat, deductible, payment - deductible


def calculate_profitability(
    *,
    selling_price_incl_vat: Decimal | str | int,
    output_vat_rate: Decimal | str | int = D("0.22"),
    procurement_price: Decimal | str | int,
    procurement_price_includes_vat: bool,
    input_vat_rate: Optional[Decimal | str | int],
    input_vat_recoverable: Optional[bool],
    direct_costs_ex_vat: Decimal | str | int = D("0"),
    profit_tax_rate: Decimal | str | int = D("0.25"),
) -> ProfitabilityResult:
    """Рассчитать раздельные коммерческую маржу и оценку прибыли после налога.

    Закупочный VAT исключается из себестоимости только если он явно включён
    в закупочную цену и признан возмещаемым. Неизвестный VAT treatment
    отклоняется, чтобы не создавать ложную точность.
    """
    if not isinstance(procurement_price_includes_vat, bool):
        raise ValueError("Признак включения НДС в закупочную цену должен быть bool")
    if input_vat_recoverable is not None and not isinstance(input_vat_recoverable, bool):
        raise ValueError("Признак возмещения входного НДС должен быть bool или None")

    selling = _decimal(selling_price_incl_vat, "selling_price_incl_vat")
    output_rate = _decimal(output_vat_rate, "output_vat_rate")
    procurement = _decimal(procurement_price, "procurement_price")
    direct_costs = _decimal(direct_costs_ex_vat, "direct_costs_ex_vat")
    profit_rate = _decimal(profit_tax_rate, "profit_tax_rate")

    if selling <= 0 or procurement < 0 or direct_costs < 0:
        raise ValueError("Цена продажи должна быть положительной, затраты — неотрицательными")
    if not D("0") <= output_rate < D("1") or not D("0") <= profit_rate <= D("1"):
        raise ValueError("Ставки НДС и налога на прибыль должны быть в диапазоне 0..1")

    input_rate = None if input_vat_rate is None else _decimal(input_vat_rate, "input_vat_rate")
    if input_rate is not None and not D("0") <= input_rate < D("1"):
        raise ValueError("Некорректная ставка входного НДС")
    if procurement_price_includes_vat and input_vat_recoverable is None:
        raise ValueError("Неизвестен статус возмещения входного НДС")
    if input_rate is None and procurement_price_includes_vat and input_vat_recoverable:
        raise ValueError("Неизвестна ставка входного НДС при возмещаемом НДС")
    if input_rate is not None and input_rate > 0 and input_vat_recoverable is None:
        raise ValueError("Неизвестен статус возмещения входного НДС")

    with localcontext() as ctx:
        ctx.prec = 80
        purchase_base = purchase_vat = payment = deductible = None
        if input_rate is not None:
            payment, purchase_base, purchase_vat, deductible, procurement_net = purchase_amounts(
                procurement, procurement_price_includes_vat, input_rate, input_vat_recoverable)
        else:
            # Legacy unknown-rate input: preserve cost estimate only; no VAT balance.
            procurement_net = procurement
        revenue_net_exact = selling / (D("1") + output_rate)
        output_vat_exact = selling - revenue_net_exact
        profit_before_tax_exact = revenue_net_exact - procurement_net - direct_costs
        estimated_tax_exact = max(D("0"), profit_before_tax_exact) * profit_rate
        net_profit_exact = profit_before_tax_exact - estimated_tax_exact
        if revenue_net_exact <= 0:
            raise ValueError("Выручка без НДС должна быть положительной")
        margin_exact = (revenue_net_exact - procurement_net) / revenue_net_exact * D("100")
        net_margin_exact = net_profit_exact / revenue_net_exact * D("100")

        return ProfitabilityResult(
            revenue_ex_vat=_money(revenue_net_exact),
            output_vat=_money(output_vat_exact),
            procurement_cost_for_profit=_money(procurement_net),
            direct_costs=_money(direct_costs),
            profit_before_tax=_money(profit_before_tax_exact),
            estimated_profit_tax=_money(estimated_tax_exact),
            estimated_net_profit=_money(net_profit_exact),
            commercial_margin_percent=_money(margin_exact),
            estimated_net_profitability_percent=_money(net_margin_exact),
            input_vat=_money(purchase_vat) if purchase_vat is not None else None,
            deductible_input_vat=_money(deductible) if deductible is not None else None,
            estimated_vat_balance=_money(output_vat_exact - deductible) if deductible is not None else None,
            procurement_ex_vat=_money(purchase_base) if purchase_base is not None else None,
            supplier_payment=_money(payment) if payment is not None else None,
            tax_data_complete=input_rate is not None,
        )


def minimum_sale_price(*, procurement_price, procurement_price_includes_vat,
                       input_vat_rate, input_vat_recoverable,
                       output_vat_rate=D("0.22"), min_margin_percent=D("0"),
                       direct_costs_ex_vat=D("0")):
    """Безопасная нижняя граница цены с НДС; точная рациональная арифметика.

    Маржа относится к закупочной себестоимости; отдельный порог исключает
    убыток с учётом известных прямых расходов. Не заменяет коммерческую сетку.
    """
    from fractions import Fraction
    if type(procurement_price_includes_vat) is not bool:
        raise ValueError("Неизвестен формат закупочной цены")
    if type(input_vat_recoverable) is not bool:
        raise ValueError("Неизвестно право на вычет НДС")
    def exact(value, name):
        if isinstance(value, (float, bool)):
            raise ValueError(f"Требуется точное десятичное значение: {name}")
        d = _decimal(value, name)
        if len(d.as_tuple().digits) > 80 or abs(d.as_tuple().exponent) > 80:
            raise ValueError(f"Недопустимая точность: {name}")
        return Fraction(d)
    p = exact(procurement_price, "закупка")
    i = exact(input_vat_rate, "входной НДС")
    o = exact(output_vat_rate, "исходящий НДС")
    m = exact(min_margin_percent, "маржа") / 100
    e = exact(direct_costs_ex_vat, "расходы")
    if p <= 0 or e < 0 or not (0 <= i < 1 and 0 <= o < 1 and 0 <= m < 1):
        raise ValueError("Недопустимые параметры финансовой защиты")
    base = p / (1 + i) if procurement_price_includes_vat else p
    effective = base if input_vat_recoverable else base * (1 + i)
    floor = max(effective / (1 - m), effective + e) * (1 + o)
    cents = -(-(floor * 100) // 1)
    if cents > 9999999999999999:
        raise ValueError("Цена выходит за диапазон NUMERIC(20,6)")
    return D(f"{cents // 100}.{cents % 100:02d}")

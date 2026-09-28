"""Interactive option selection for get_product (Catalog Lookup specification).

Given a product, the buyer's `selected` options and `preferences`, work out:

* the effective selections (after relaxation when nothing matches),
* the featured variant (first element) and the other variants that match,
* `available` / `exists` signals for every option value.
"""

from ucp_sdk.models.schemas.shopping.catalog_lookup import DetailProduct
from ucp_sdk.models.schemas.shopping.types.product import Product
from ucp_sdk.models.schemas.shopping.types.selected_option import SelectedOption
from ucp_sdk.models.schemas.shopping.types.variant import Variant

Selection = dict[str, str]  # option name -> label


def _options_of(variant: Variant) -> Selection:
    return {option.name: option.label for option in variant.options or []}


def _matches(variant: Variant, selection: Selection) -> bool:
    options = _options_of(variant)
    return all(options.get(name) == label for name, label in selection.items())


def _is_available(variant: Variant) -> bool:
    return bool(variant.availability and variant.availability.available)


def _featured(variants: list[Variant]) -> Variant:
    """Prefer the first purchasable variant; otherwise the first one."""
    return next((v for v in variants if _is_available(v)), variants[0])


def _relax(variants: list[Variant], selection: Selection, preferences: list[str]) -> Selection:
    """Drop selections until at least one variant matches.

    Options missing from `preferences` are dropped first, then options from
    the end of `preferences` towards the front.
    """
    ranked = [name for name in dict.fromkeys(reversed(preferences)) if name in selection]
    drop_order = [name for name in selection if name not in preferences] + ranked
    selection = dict(selection)
    while selection and not any(_matches(v, selection) for v in variants):
        selection.pop(drop_order.pop(0))
    return selection


def detail_product(
    product: Product,
    selected: list[SelectedOption] | None,
    preferences: list[str] | None,
    requested_variant_id: str | None = None,
) -> DetailProduct:
    variants = product.variants
    requested = next((v for v in variants if v.id == requested_variant_id), None)

    if requested is not None:
        # A variant ID fully determines the selection; `selected` is ignored.
        featured, effective = requested, _options_of(requested)
    elif selected:
        wanted = {option.name: option.label for option in selected}
        effective = _relax(variants, wanted, preferences or [])
        featured = _featured([v for v in variants if _matches(v, effective)])
    else:
        featured = _featured(variants)
        effective = _options_of(featured)

    others = [v for v in variants if v is not featured and _matches(v, effective)]

    options = []
    for option in product.options or []:
        values = []
        for value in option.values:
            probe = {**effective, option.name: value.label}
            candidates = [v for v in variants if _matches(v, probe)]
            values.append(
                {
                    **value.model_dump(exclude_none=True),
                    "available": any(_is_available(v) for v in candidates),
                    "exists": bool(candidates),
                }
            )
        options.append({"name": option.name, "values": values})

    data = product.model_dump(mode="json", by_alias=True, exclude_none=True)
    data["variants"] = [v.model_dump(mode="json", by_alias=True, exclude_none=True) for v in [featured, *others]]
    data["options"] = options or None
    # Required whenever the product has options (empty if every selection was relaxed).
    selections = [{"name": name, "label": label} for name, label in effective.items()]
    data["selected"] = selections if options else None
    return DetailProduct.model_validate(data)

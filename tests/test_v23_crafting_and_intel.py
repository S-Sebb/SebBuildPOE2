"""Wave 23 regression tests: Flux, Sanctification, 1.0.1 extras, economy realism & build_intel."""

from __future__ import annotations

from dataclasses import replace

from sebbuild_poe2.core import item_model as im
from sebbuild_poe2.unified import catalog as cat
from sebbuild_poe2.unified import gear_synth as gs
from sebbuild_poe2.unified.specs import get_build_spec


def _mk_res_rare(stage) -> im.LiteralItem:
    bdef = cat.get_base_def("Iron Ring")
    affs = [
        im.ValidatedAffix(
            table="Rings",
            mod_name="ofTheVolcano",
            gen="suffix",
            level=70,
            families=("FireResistance",),
            values=(35.0,),
            text="+35% to Fire Resistance",
            affix_tier=1,
            tags=(),
        ),
        im.ValidatedAffix(
            table="Rings",
            mod_name="AbyssHybrid",
            gen="suffix",
            level=70,
            families=("ColdAndChaosResistance",),
            values=(20.0, 15.0),
            text="+20% to Cold and Chaos Resistances",
            affix_tier=1,
            is_desecrated=True,
            tags=(),
        ),
    ]
    it = im.LiteralItem(
        slot="Ring1",
        name="Test Ring",
        base_name=bdef.base_name,
        rarity="Rare",
        ilvl=82,
        quality=0,
        affixes=affs,
    )
    return cat.finalize_unified_item(it, base_def=bdef)


def test_flux_res_swap_preserves_desecrated_and_prevents_duplicates() -> None:
    spec = get_build_spec("maa_sword")
    late = next(s for s in spec.stages if s.tier == "late")
    ring = _mk_res_rare(late)

    swapped = gs.synthesize_flux_res_swap("Ring1", ring, late, "light", source_res="fire")
    assert swapped is not None
    assert any("Lightning Resistance" in a.text for a in swapped.affixes)
    assert any(a.is_desecrated for a in swapped.affixes)
    assert "[flux_swap:Crackling Flux]" in (swapped.notes or "")

    # Duplicate resistance rejected.
    assert gs.synthesize_flux_res_swap("Ring1", swapped, late, "light") is None
    # Corrupted & sanctified rejected.
    ring_c = replace(ring, is_corrupted=True)
    ring_s = replace(ring, is_sanctified=True)
    assert gs.synthesize_flux_res_swap("Ring1", ring_c, late, "light") is None
    assert gs.synthesize_flux_res_swap("Ring1", ring_s, late, "light") is None

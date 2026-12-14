# SebBuildPOE2

Open-source **Path of Exile 2 (1.0)** discrete-event combat simulators, passive tree optimizers, and 10-stage in-game BuildPlanner + PoB2 XML generators.

Every gem ID, support legality check, rare affix roll, passive node stat, and weapon/armour base is validated directly against verbatim PoE2 1.0 reference data (`data/reference/` and `data/poe2db_1.0/`).

## Included Builds

| Build | Language | Stages | Progression |
|---|---|---|---|
| **Invoker Dagger** (`Monk2`) | English | Acts 1–6 + Early / Mid / Late / Chase | 0-respec nested passive chain (`19 → 119` pts), Triple-Ele Honed Daggers, Shadow Assault + Eclipse + Unbound Avatar |
| **Master at Arms Sword** (`Duelist1`) | Official `zh-TW` | Acts 1–6 + Early / Mid / Late / Chase | 0-respec `Act 1 → Late`, Cloak of Flame + Malice Impale + Worldcutter / Cyclone Weapon-Lock Set I/II |

Generated `.build` files and PoB2 XML/codes live in `builds/invoker_dagger_en/` and `builds/maa_sword_zh_tw/`.

## Repository Layout

```text
SebBuildPOE2/
├── src/sebbuild_poe2/
│   ├── cli.py                # Unified CLI (`sebbuild build|optimize`)
│   ├── core/                 # Shared paths, passive tree graph, PoB2/BuildPlanner schema helpers
│   ├── invoker/              # Invoker Dagger simulator, items, nested optimizer, and 10-stage builder
│   └── maa_sword/            # Master at Arms Sword 48-cycle engine, items, optimizer, and 10-stage builder
├── data/
│   ├── reference/            # PoE2 1.0 passive tree JSON, BuildPlanner Draft 2020-12 schema, patch notes
│   ├── poe2db_1.0/           # Verbatim PoE2DB 1.0 gem, keyword, rune, unique, and mods_json dumps
│   └── results/              # Audited simulator & optimizer snapshots
├── builds/
│   ├── invoker_dagger_en/    # 10-stage English .build pack + PoB2 XML
│   └── maa_sword_zh_tw/      # 10-stage Official zh-TW .build pack + PoB2 XML
├── docs/                     # Build design principles and datamine index
└── tests/                    # Schema, PoE2DB legality, topology, and offline determinism tests
```

## Quick Start

```bash
pip install -e ".[dev]"

# Rebuild both 10-stage packs offline (reusing existing poe.ninja links)
sebbuild build all --no-upload

# Rebuild and publish fresh PoB2 links to poe.ninja
sebbuild build invoker
sebbuild build maa

# Re-run full discrete-event optimizations
sebbuild optimize invoker
sebbuild optimize maa

# Run full verification & regression suite
pytest
```

## License

Licensed under the [Apache License 2.0](LICENSE).

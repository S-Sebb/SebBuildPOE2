# SebBuildPOE2

Finds, simulates and exports Path of Exile 2 (1.0.1) builds. An optimizer searches skills, supports, passives, gear and jewels for ten stages, from Act 1 to the late endgame. Every candidate is judged in simulated fights, and the result is written as in-game BuildPlanner files (`.build`) and PoB2 XML. Everything is written in [Blood](https://blood-lang.org) under `native/blood/`, and the game data is in `data/`.

`builds/` holds the finished builds: a Chayula Dagger (Monk, English) and a Master at Arms Sword (Duelist, Traditional Chinese).

## Run

Needs Blood `0.0.28`, `clang` and `lld`. Live PoB2 checks also need LuaJIT and `SEBBUILD_POB2_SRC`.

```bash
curl -fsSL https://blood-lang.org/install.sh | sh -s -- --version 0.0.28 --root "$HOME/.blood"
export PATH="$HOME/.blood/bin:$PATH" BLOOD_CC=clang

cd native/blood   # the tests find the data from here
blood check && blood lint && blood test --release
blood build pkg/sebbuild_cli --release --emit exe --opt 3 --lto thin -o ../../target/sebbuild
cd ../..

target/sebbuild --help
target/sebbuild sim chayula_dagger --stage 10
# A quick search that needs no PoB2 and leaves builds/ alone
target/sebbuild unified chayula_dagger --fast --no-upload --skip-pob-ehp --out-dir scratch/fast
```

Without `--out-dir`, `unified` writes into `builds/`, and without `--no-upload` it uploads to poe.ninja.

## License

[Apache License 2.0](LICENSE). `data/reference/public_choices.json` is counted from the [PoB Redux build corpus](https://github.com/pobredux/corpus-public), licensed [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).

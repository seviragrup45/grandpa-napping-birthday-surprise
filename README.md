[![make.fun](https://make.fun/badge/u-nenkmaulana98-ops-one-image-grandpa-napping-through-3e695401.svg)](https://make.fun/c/u-nenkmaulana98-ops-one-image-grandpa-napping-through-3e695401)
[![rank](https://make.fun/badge/u-nenkmaulana98-ops-one-image-grandpa-napping-through-3e695401/seviragrup45/grandpa-napping-birthday-surprise/rank.svg)](https://make.fun/c/u-nenkmaulana98-ops-one-image-grandpa-napping-through-3e695401/leaderboard)
[![reward](https://make.fun/badge/u-nenkmaulana98-ops-one-image-grandpa-napping-through-3e695401/seviragrup45/grandpa-napping-birthday-surprise/reward.svg)](https://make.fun/c/u-nenkmaulana98-ops-one-image-grandpa-napping-through-3e695401)

# Grandpa Napping Through His Own Birthday Surprise

A warm, picture-book-style digital illustration generated deterministically from scratch using only the Python 3 standard library.

In the center of a cozy living room, Grandpa is fast asleep in his favorite wingback armchair—party hat slipped sideways, blanket tucked over his lap, mouth wide open mid-snore—while his family surrounds him frozen between shouting "SURPRISE!" and desperately shushing each other behind a glowing birthday cake, balloons, and bunting.

Rendered internally at 2048×2048 with a custom pure-Python rasterizer (rotated ellipses, scanline polygons, rounded rectangles, Bezier curves, radial lighting, and ink outlines), downsampled 2× to 1024×1024 RGB, and encoded directly to PNG with `zlib` and `struct`.

## Run

Requires Python 3 standard library only (no third-party packages).

```bash
python3 main.py
```

By default, writes the output image to `/output/entry.png`. Set `MAKEFUN_OUTPUT_DIR` to write to a custom directory:

```bash
MAKEFUN_OUTPUT_DIR=./preview python3 main.py
```

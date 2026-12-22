# Trainer and Advisor artwork

Open **Configuration → Appearance**, choose built-in text cards, the bundled
White deck, or a local card deck folder, and inspect the five-card preview.
**Save** applies it to the Trainer, Explorer and Advisor's selected-hand
header. **Revert** abandons the staged choice; **Use text cards** returns to
the built-in appearance on the next save.
The compact 52-card selection grid deliberately keeps its rank/suit buttons
for readability and keyboard focus. No training data is reloaded when the
artwork alone changes.

A deck uses the same face filenames as the FPDB-3 replayer: 52 SVG files,
one per card, e.g. `s_a.svg`, `h_k.svg`, `d_10.svg`, `c_2.svg`.
All faces must be valid SVG. Invalid or missing artwork falls back to rank
and suit text. The user path is retained if a removable drive is absent.
Card backs are not needed in a preflop decision and are not displayed.

The bundled White pack contains 52 face SVGs by Nicu Buculei, copied without
modification from the FPDB-3 `gfx/cards/white` folder. The artist's own
playing-card page states the original public-domain dedication and permits
use under CC0; the pack carries a machine-readable provenance manifest.
Uncleared four-colour packs and the Obsidian skin are not bundled. Local packs
remain user-supplied. Before bundling other artwork, record its author, source,
licence and modifications beside the pack. A shared package is not required
for format interoperability (#117).

## Table skins

The same Appearance panel offers the built-in table, the bundled Aurora skin,
and a local skin folder, independent of the deck. Aurora is original SVG artwork
created for PreflopAdvisor and licensed under MIT; its adjacent `skin.json`
records provenance. The preview uses a synthetic six-seat decision. Layer names
match the FPDB-3 format: `background.svg`, `table_felt.svg`, `table_frame.svg`,
`player_frame.svg`, and `player_active_frame.svg`. Missing or invalid layers use built-in drawing.
An optional `skin.json` declares `{"felt_shape":"stadium"}`; the default is
`ellipse`. Both surfaces use the same coordinates for felt and rail.
The active frame is the **hero**, not the previous actor. Live amounts, pot,
positions, actions, dealer marker and actual hero cards are drawn separately.
The player plate and pot have their own contrast-protected area.

Choose **Use built-in table** and save to reset the skin. A missing saved folder
is retained, in case the drive is disconnected. Third-party skin graphics are
not shipped and no FPDB branding is included. Only the documented layers are
read; tournament headers are not used in the Trainer.

## Chips

The optional chip display has three independent modes:

- **Total pot** (default): one symbolic stack beside the exact total.
- **Seat commitments (including antes)**: symbolic markers near their seats,
  with the exact total still written in the centre. The marker is omitted if
  its reserved area is already occupied.
- **Off**: exact text only.

These are deliberately denomination-free symbols, not an inventory of
physical chips. `Seat.committed` includes the ante and the bet, whereas the
live bet excludes the ante. The table model does not expose a separate
live-bet/ante breakdown; the two chip modes therefore never draw both total
and individual contributions as stacks. Unknown monetary values draw no
chips. This preserves the existing state and scoring contract.

## Reproducible visual review (#116)

From a checkout with the project's environment:

```sh
uv run python scripts/capture_trainer.py --out visual-qa
uv run python scripts/capture_trainer.py --out visual-qa-local --deck /path/to/faces --skin /path/to/skin
```

This uses a fresh offscreen Qt process per DPR (1, 1.5, 2), renders the actual
widget at 460×260 and 900×480, and records the physical pixel dimensions,
platform, Qt version, fonts, revision, scenario and artwork SHA-256 values
in a manifest. Inputs are synthetic: 2, 6, 7, 8 and 9 seats, 2/4/5 cards,
all-ins, folds, antes, a long stack, an unknown pot and an empty table.
All three chip modes are rendered. When local artwork is supplied, the
built-in and local appearances are both captured. `--quick` provides a
one-frame smoke check; no mandatory screenshot service is used.

Review the output visually, especially rank/suit recognition without
colour, low-contrast art, alignment, long amounts and marker placement.
Geometry tests separately assert bounds and non-overlap across all seat
counts/contours/hand sizes. Linux offscreen review is not certification
of installed Windows or macOS builds. Complete installed-platform checks
and refresh README images from the accepted artwork before closing #116.

## Shared UI package decision (#117)

Keep the file format as the interoperability boundary for now. This keeps
Advisor MIT and standalone and removes any version lock between the FPDB and
Advisor applications. A separate library would need its own release process,
dependency pinning, wheel/frozen packaging, tests, and contributor-rights
review, for relatively small duplicated presentation readers. Reassess
after real approved deck and skin packs have shipped in both applications.
A possible assets-only repository containing only individually cleared
artwork is a smaller next step. Do not copy AGPL renderer modules into this
repository or assume an artwork's licence from its directory name.

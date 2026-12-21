# Trainer and Advisor artwork

Open **Configuration → Appearance**, choose a local card deck folder, and
inspect the five-card preview. **Save** applies it to the Trainer, Explorer
and Advisor's selected-hand header. **Revert** abandons the staged choice;
**Use text cards** returns to the built-in appearance on the next save.
The compact 52-card selection grid deliberately keeps its rank/suit buttons
for readability and keyboard focus. No training data is reloaded when the
artwork alone changes.

A deck uses the same face filenames as the FPDB-3 replayer: 52 SVG files,
one per card, e.g. `s_a.svg`, `h_k.svg`, `d_10.svg`, `c_2.svg`.
All faces must be valid SVG. Invalid or missing artwork falls back to rank
and suit text. The user path is retained if a removable drive is absent.
Card backs are not needed in a preflop decision and are not displayed.

No FPDB-3 code or artwork is distributed by this change. Local packs are
user-supplied. Before bundling any artwork, record its author, original
source, licence and modifications beside the pack, including any rights
required to redistribute a modified version. See #108 and #114. A shared
package is not required for format interoperability (#117).

## Table skins

The same Appearance panel accepts a local skin folder, independent of the deck.
The preview uses a synthetic six-seat decision. Layer names match the FPDB-3
format: `background.svg`, `table_felt.svg`, `table_frame.svg`, `player_frame.svg`,
and `player_active_frame.svg`. Missing or invalid layers use built-in drawing.
An optional `skin.json` declares `{"felt_shape":"stadium"}`; the default is
`ellipse`. Both surfaces use the same coordinates for felt and rail.
The active frame is the **hero**, not the previous actor. Live amounts, pot,
positions, actions, dealer marker and actual hero cards are drawn separately.
The player plate and pot have their own contrast-protected area.

Choose **Use built-in table** and save to reset the skin. A missing saved folder
is retained, in case the drive is disconnected. Third-party skin graphics are
not shipped and no FPDB branding is included. Only the documented layers are
read; tournament headers are not used in the Trainer.

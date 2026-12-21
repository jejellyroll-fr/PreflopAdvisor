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

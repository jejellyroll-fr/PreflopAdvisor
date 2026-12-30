# FPDB synthetic opportunity export

`opportunities.json` and `manifest.json` are copied without modification from
`jejellyroll-fr/fpdb-3` at commit `33db77f59378f63d947ba16d80747bf5dce98e55`,
under `tests/fixtures/preflop_reader_1280/`. FPDB's contract test generates the
fixture from its synthetic PokerStars hand histories. The local row map is
intentionally excluded.

This fixture checks the incoming opportunity contract. It does not certify
strategy matching or a return-file import in FPDB.

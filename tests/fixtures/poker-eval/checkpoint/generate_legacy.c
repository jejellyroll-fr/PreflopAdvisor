#include <poker_eval/solver/pe_persist.h>
#include <poker_eval/solver/pe_ports.h>
#include <stdio.h>
#include <stdlib.h>
int main(int argc, char **argv) {
    if (argc != 3) return 1;
    unsigned version = (unsigned)strtoul(argv[1], NULL, 10);
    const pe_persist_ops_t *writer = pe_persist_checkpoint_ops_versioned(version);
    const pe_storage_ops_t *storage = pe_storage_ram_ops();
    pe_solver_config_t config = pe_solver_config_default();
    pe_persist_target_t target = {0};
    void *state = NULL;
    if (!writer || !storage || storage->create(&state, 1u)) return 2;
    pe_infoset_id_t id = storage->resolve(state, 0x77, 2u, 3u, 2);
    if (id == PE_INFOSET_ID_INVALID) return 3;
    size_t length = 0;
    double *values = storage->values(state, id, PE_VALUES_REGRET, &length);
    if (!values || length != 6u) return 4;
    values[0] = 1.25;
    values[5] = -3.5;
    target.path = argv[2];
    target.game_hash = 0x11112222;
    target.tree_hash = 0x33334444;
    int result = writer->save(NULL, &target, &config, storage, state, 42u);
    storage->destroy(state);
    return result != 0;
}

# Synthetic data plugins

The default world remains `halcyon`. Additional worlds are independently installed
Python distributions; the core wheel does not bundle either example pack. Everything
is fictional and uses reserved `.example` domains.

From a checkout, build and install either or both wheels in the same environment as
`emulators` (the examples below use `uv`; no publishing is needed):

```shell
uv build --wheel data-plugins/logistics --out-dir ./dist
uv build --wheel data-plugins/b2b-saas --out-dir ./dist
uv pip install dist/emulators_data_logistics-0.1.0-py3-none-any.whl
uv pip install dist/emulators_data_b2b_saas-0.1.0-py3-none-any.whl
emulators data-plugins
emulators world --data-plugin logistics
emulators info google --data-plugin b2b-saas
emulators serve --data-plugin logistics
```

Use `EMULATORS_DATA_PLUGIN=logistics` to set the default for a process. An explicit
`--data-plugin` or `EmulatorHub(data_plugin="halcyon")` overrides the environment.
If neither is set, existing Halcyon behavior and IDs are unchanged. Unknown names,
duplicate entry-point names, and invalid factories fail with an actionable error.
Listing reads distribution metadata and does not import plugin code. Install plugins
only from sources you trust: selecting a pack executes its Python factory.

```python
from emulators.core.hub import EmulatorHub

hub = EmulatorHub(providers=["google", "quickbooks"], data_plugin="b2b-saas",
                  seed="demo", anchor="2026-10-16")
```

For a fixed seed and UTC anchor date each example is deterministic. Its world seed
is namespaced by pack name, keeping tenant and generated identifiers distinct from
other packs and from Halcyon. Runtime provider IDs use the same isolation. Reset
restores the selected world's initial provider snapshots without reloading the pack.

## Example data and limits

The [company fixture catalog](company-fixtures.md) includes five additional
profiles across three industries and several sizes.

`logistics` is Northstar Freight Network, with freight customers and delivery
planning; `b2b-saas` is Orbit Workflow Cloud, with business software customers and
adoption planning. Both adapt a private copy of the existing generated world: they
change organization and customer identities, engagement names, and client-linked
document and meeting context. Existing people, role hierarchy, finances, amounts,
relationships, schedules and much baseline advisory vocabulary remain. They are
examples of linked synthetic datasets, not complete freight operations, inventory,
subscription billing or industry-specific application simulations. In-process
Google Directory and QuickBooks company/customer reads and reset behavior are tested
for both. All discovered providers are smoke-tested for startup; provider-specific
hard-coded Halcyon labels and behavior may remain elsewhere.

## Author contract

Declare a unique name in the `emulators.data_plugins` entry-point group. `halcyon`
is reserved. The entry point must resolve to a callable accepting `(seed: str,
anchor: datetime) -> emulators.world.model.World`. The loader passes an aware UTC
anchor. A factory should return deterministic, internally consistent records and
use pack-specific seed namespaces when generating IDs. Never mutate the cached
result of `build_world`, its nested lists, global generator tables or another pack's
world. Use `.example` domains and the repository's fictional phone ranges. The hub
passes the returned World to existing providers and snapshots their initial state;
the plugin does not modify provider code or bypass their authorization rules.

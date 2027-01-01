# Model routing

`devkit/memory/routing.json` maps each kind of task to a tier (none, small, medium, high) and each tier to a model.

- Parsing, metrics and formatting use plain code, never a model.
- Research, routine code, debugging and evaluation use the medium tier. Architecture and security use the high tier.
- Two failures move a task up one tier, once.

The model names are empty on purpose: they depend on the provider and its current prices, which have not been
chosen. The routing logic does not change when they are filled in.

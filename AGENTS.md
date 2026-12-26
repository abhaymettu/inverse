# Working on Inverse

Keep standard application operations separate from the engine that chooses them. A calculation can be opaque. Never give the engine a hidden inverse, a target-specific action list or expected answers.

Use disposable local data and deterministic examples. Do not act on live applications. Show the original state, constraints, plan, effects and evidence of replay. Test interacting actions, stale previews and failed writes. State search bounds and distinguish a useful plan from a proven optimum.

Keep the package reusable and the examples independently shareable. Keep experiment records outside the package. Use path-specific commits for concurrent work. Public release requires the owner's decision.

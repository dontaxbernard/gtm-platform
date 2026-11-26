# {{display_name}}: GTM workspace

This workspace holds {{display_name}}'s outbound brain: context, pre-registered experiments, metric snapshots, winners, anti-patterns and playbooks. It belongs to {{display_name}} and stays with {{display_name}}.

- Start sessions with `gtm start {{client_id}}`, which loads the sending-tool key for this session only.
- Use the `gtm` plugin skills: `/gtm:client-brain` before writing copy, `/gtm:shared-brain` to check what has worked elsewhere, `/gtm:experiment` to plan, run and conclude tests, `/gtm:sending-tool` for campaigns and metrics.
- `shared/` is a read-only, local copy of the operator's shared brain. It is not committed here.
- Never hand-edit `index.json`, `snapshots/` or the computed fields of a decision; the scripts own them.
- No prospect-level data in this repo: segments and personas only, aggregate metrics only.

## Notes for this company
- (Add anything Claude should know that doesn't fit the context files.)

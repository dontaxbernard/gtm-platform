# gtm-review: your personal GTM home

Private to you. It holds what lets the platform work across companies without mixing their data:

- `registry/clients.json`: every company you have worked at (id, names, domains, repo, status, `share_lessons`). It is the identity denylist: those names can never be written into the shared brain. Entries are never deleted; a company you left is `inactive`.
- `offboarding/`: a removal receipt for every company you have left.
- `clients/` (not committed): links to your local company workspaces, read by the Friday review.
- `shared/` (not committed): your working copy of the shared brain.

The salt that turns company ids into anonymous `client_ref` hashes is stored in your keychain or password manager, never here.

Everyday commands, from anywhere:
```
gtm onboard <company-id>   # new company: store its sending-tool key, create its workspace, register it
gtm start <company-id>     # work in that company's workspace
gtm offboard <company-id>  # leaving: withdraw its lessons, delete its key and local data, print a receipt
```

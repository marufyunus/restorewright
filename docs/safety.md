# Permissions and safety

A restored guest is a clone of a live one. Started carelessly, it could claim the same address,
send the same e-mails or write to the same folders. These are the rules that prevent that.

## What it will not do

- **Overwrite a guest.** Restores never use `force`, so Proxmox refuses a VMID that is in use.
- **Delete anything outside the reserved range.** Within a run, it deletes only a guest whose
  restore it saw succeed. `cleanup` also requires the `restorewright` tag, and `--yes`.
- **Start a guest that is not isolated.** After changing the settings it reads them back, and
  starts the guest only if no hazard is left.

## What counts as a hazard

| Setting | What happens |
|---|---|
| `net*` | Link set to down |
| `hostpci*`, `usb*`, `serial*`, `parallel*`, `virtiofs*`, `dev*` | Removed |
| `hookscript` | Removed, because it would run on the host |
| Bind mounts and passed-through disks | Removed from the copy |
| ISO images | Ejected |
| `onboot` | Turned off |
| Disks on any storage except the restore storage | Not started |
| `args`, raw `lxc.*` lines | Not started, because only root may change them |

## Reduce the risk further

- Reserve a VMID range that nothing else uses, and put it in a resource pool.
- Give the token rights only on that pool, the backup storage and the restore storage.
  Proxmox then enforces the limits even if this tool has a bug.
- Use a restore storage that production guests do not use.
- Keep the token in a root-only environment file, never in the TOML file.

## Known limits

- Your checks run inside the copy with the agent's rights, usually root. Use read-only commands.
- Command output is not recorded, because it could contain private data. Only exit codes are.
- Containers have no agent, so they reach level `booted` at most.
- Restoring a container with bind mounts may need root rights in Proxmox.
- With no network, services that wait for one can take longer to boot. Raise `boot_timeout`.
- Guests with several disks have all of them restored to one storage.
- If a restore fails or times out, the tool deletes nothing and asks you to check that VMID.

## The ledger

Each line contains the SHA-256 hash of the line before it. `restorewright verify` finds edited,
removed or reordered entries. It cannot find entries cut off the end, or a file that was rebuilt
from scratch. To cover that, store the head hash printed by `verify` somewhere else.

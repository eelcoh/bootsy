# Using bootsy-server

Covers the K3s/KubeVirt/Agent Substrate parts of the `server` image and the
bundled basic desktop. For install/first-boot basics common to both
flavors, see the [top-level README](../README.md).

## First boot

`k3s.service` starts immediately (no network required — the binary is baked
into the image). `kubevirt-bootstrap.service` waits for the K3s API, reconciles the KubeVirt
operator + CR pinned in `/etc/kubevirt-version`, and waits for the pinned
version to become available.
`agent-substrate-bootstrap.service` waits for K3s *and* the local
`docker-distribution` registry, then deploys Agent Substrate's control plane
(this one needs network on first boot — it builds Substrate from source with
`ko` and pushes to the local registry). Give it a few minutes, then check:

```sh
sudo k3s kubectl get nodes
sudo k3s kubectl get pods -n kubevirt
sudo k3s kubectl get pods -n ate-system
```

`/etc/rancher/k3s/k3s.yaml` contains cluster-administrator credentials and is
root-only (`0600`). Cluster-admin can create privileged workloads and should
be treated as host-root access. Use `sudo k3s kubectl` for local administration;
it selects K3s's local kubeconfig without relying on sudo preserving shell
environment variables. Root login shells also get `KUBECONFIG` from
`/etc/profile.d/k3s-kubeconfig.sh`. Ordinary users' kubeconfig settings are left
alone; use separately issued, RBAC-scoped credentials for unprivileged access,
not a copy of the administrator kubeconfig.

### Existing installations

After booting the updated image, check `sudo systemctl cat k3s.service` and any
local K3s configuration for old `--write-kubeconfig-mode=644`,
`K3S_KUBECONFIG_MODE`, or `write-kubeconfig-mode` overrides. Locally modified
files under `/etc` can survive image updates; remove permissive overrides or
set their mode to `600`, then restart K3s during a maintenance window:

```sh
sudo systemctl daemon-reload
sudo systemctl restart k3s.service
sudo chown root:root /etc/rancher/k3s/k3s.yaml
sudo chmod 0600 /etc/rancher/k3s/k3s.yaml
sudo stat -c '%a %U:%G %n' /etc/rancher/k3s/k3s.yaml
sudo k3s kubectl get nodes
```

The final mode must be `600 root:root`, including after another K3s restart.
A one-time `chmod` alone is not sufficient if K3s is still configured to write
world-readable credentials. Verify an ordinary non-root account cannot read
the file. Previously copied administrator credentials remain privileged;
restricting this file does not revoke copies.

Every interactive shell also opens with a `fastfetch` banner (the Boxed
logo plus OS/kernel/CPU/memory info) — wired up in `base`, so it's on
both flavors.

`bootsy-status` gives a host overview; `sudo bootsy-health` checks K3s,
PostgreSQL, and the local registry. The latter also runs every 15 minutes and
records failures in the journal. Cockpit, storage/UPS tools, PCP, and Node
Exporter are installed. Cockpit is enabled but intentionally reachable only
through an SSH tunnel, while Node Exporter remains disabled until an operator
chooses a monitoring network. See
[`docs/remote-access.md`](docs/remote-access.md).

The daily restic timer is inert until `/etc/bootsy/backup.conf` exists. Start
from `/usr/share/bootsy/backup.conf.example`, provide a protected password
file, then test with `sudo systemctl start bootsy-backup.service`. It covers
host configuration, K3s state, the local registry, and a PostgreSQL logical
dump; restore testing and an off-host repository remain operator decisions.

## Bootstrap recovery and image upgrades

Both cluster bootstrap services reconcile resources on every boot or explicit
service restart, even when their namespaces already exist. There is no
namespace-based installation-success shortcut:

- **KubeVirt:** server-side applies the pinned operator manifest, waits for CRD
  establishment and the operator rollout, applies the KubeVirt CR, then waits
  for the observed version to match the image and for availability. The image
  owns operator-manifest resources and takes field ownership from older
  installers. Conflicts on the user-facing KubeVirt CR are not forced; resolve
  conflicting local settings explicitly if reconciliation fails.
- **Substrate:** reuses a writable source copy under
  `/var/lib/agent-substrate/<version>`, regenerates/applies the complete CRD set,
  reruns the pinned upstream installer, and waits for control-plane workloads
  and the Valkey initialization job. `.source-ready` records only a completed
  source copy, not a successful installation. The pinned `v0.0.0` installer
  uses apply for workloads and preserves existing prerequisite secrets; failed
  installation attempts can be rerun without deleting the namespace.

Reconciliation can access release manifests, build tooling, modules, and image
registries on **subsequent boots too**; allow network access and startup time.
Substrate's source/build caches are retained, but the build/deploy commands
still run. Workload names/readiness checks are tied to the pinned source and
must be reviewed when changing `SUBSTRATE_VERSION`.

Each failed attempt is visible as a service failure and retried after 30
seconds. An attempt is bounded to 30 minutes for KubeVirt and 60 minutes for
Substrate, including waits inside upstream scripts. To investigate a persistent
failure without repeated attempts:

```sh
sudo systemctl stop kubevirt-bootstrap.service agent-substrate-bootstrap.service
sudo journalctl -u kubevirt-bootstrap.service -u agent-substrate-bootstrap.service
# After resolving the cause, restart the affected service(s).
sudo systemctl start kubevirt-bootstrap.service agent-substrate-bootstrap.service
```

An image with a new pinned version attempts to reconcile that version against
existing cluster state; Substrate gets a separate working directory. This is
**not** a general-purpose migration or downgrade mechanism. Review upstream
upgrade paths and back up state before changing versions. Immutable Kubernetes
resources (for example a changed Job template), schema changes, or local field
conflicts may require a deliberate operator migration. Do not delete namespaces
or persistent volumes to bypass these errors. A bootc rollback does not roll
back cluster data, and may attempt an unsupported control-plane downgrade.

## Deploying containers to K3s

A normal single-node K3s cluster — `traefik` and `servicelb` are disabled
(no ingress/LB needed on a single box), everything else is stock.

```sh
sudo k3s kubectl apply -f hello.yaml
```

Locally built image, nothing pushed anywhere:

```sh
podman build -t local/myapp:dev .
podman save local/myapp:dev | sudo k3s ctr images import -
```

Reference `local/myapp:dev` with `imagePullPolicy: IfNotPresent` (or
`Never`) so K3s doesn't try to pull it from a registry.

## Running VMs in KubeVirt

`virtctl` is baked into `/usr/local/bin`, pinned to match the deployed
KubeVirt release. Only the core operator+CR are installed (no CDI), so the
straightforward way to get a disk image into a VM is **containerDisk**:

```dockerfile
FROM scratch
COPY my-disk.qcow2 /disk/
```

```sh
podman build -t ghcr.io/you/my-vm-disk:latest -f Containerfile.disk .
podman push ghcr.io/you/my-vm-disk:latest
```

```yaml
apiVersion: kubevirt.io/v1
kind: VirtualMachine
metadata:
  name: my-vm
spec:
  running: false
  template:
    spec:
      domain:
        cpu: {cores: 2}
        resources:
          requests: {memory: 2Gi}
        devices:
          disks:
            - name: rootdisk
              disk: {bus: virtio}
            - name: cloudinitdisk
              disk: {bus: virtio}
      volumes:
        - name: rootdisk
          containerDisk:
            image: ghcr.io/you/my-vm-disk:latest
        - name: cloudinitdisk
          cloudInitNoCloud:
            userData: |
              #cloud-config
              password: changeme
              chpasswd: {expire: false}
```

```sh
sudo k3s kubectl apply -f my-vm.yaml
sudo virtctl --kubeconfig=/etc/rancher/k3s/k3s.yaml start my-vm
sudo virtctl --kubeconfig=/etc/rancher/k3s/k3s.yaml console my-vm
# Keep the graphical viewer unprivileged: connect it to the printed local port.
sudo virtctl --kubeconfig=/etc/rancher/k3s/k3s.yaml vnc --proxy-only my-vm
sudo virtctl --kubeconfig=/etc/rancher/k3s/k3s.yaml stop my-vm
```

> Want URL- or upload-based disk imports (`virtctl image-upload`,
> DataVolumes from a URL)? That needs CDI installed separately — it isn't
> part of this image's bootstrap step.

## Deploying agents on Agent Substrate

The control plane (CRDs, api-server, atenet-router, valkey) comes up fully
automatically with no external credentials needed. Deploying actual agent
workloads (`ActorTemplates`/`WorkerPools`/`SandboxConfigs`) is bring-your-own-harness —
Agent Substrate is framework-agnostic (LangChain, MCP servers, Claude Code
are all compatible per its own docs). See
[substrate's demos](https://github.com/agent-substrate/substrate/tree/main/demos)
for worked examples. Images you build for your own actors can go through the
same local registry the bootstrap script uses: `localhost:5000`.

## PostgreSQL

A native host service, not a K3s workload — it comes up on boot regardless
of cluster state. Data lives under `/var/lib/pgsql/data`, initialized once
by `postgresql-bootstrap.service` on first boot.

```sh
sudo -u postgres psql                          # local admin shell
sudo -u postgres createuser --pwprompt myapp
sudo -u postgres createdb --owner=myapp myapp
```

Fedora's defaults ship as-is: listening on `localhost` only, peer/ident
auth for local connections. If you need it reachable from K3s pods or over
the network, that's on you to configure (`postgresql.conf`'s
`listen_addresses`, `pg_hba.conf`) — nothing here changes those defaults.

## The bundled desktop

`niri` + `DankMaterialShell` is installed but the box boots headless
(`multi-user.target`) by default:

```sh
sudo systemctl start graphical.target       # this boot only
sudo systemctl set-default graphical.target  # persist across reboots
```

Login uses `tuigreet` (not DMS's own bundled greeter — see
[`../CLAUDE.md`](../CLAUDE.md) for why); it's a single fixed session, no
picker, no theming, no dev-experience layer. If you want the full desktop
experience with Niri/COSMIC switching and the bluefin-dx-inspired dev tools,
that's what `bootsy-desktop` is for.

When launching directly from a TTY, use `niri-session`; plain `/usr/bin/niri`
starts only the compositor and omits the full graphical-session integration
needed by desktop services. For convenience, the server's default zsh setup
maps a no-argument `niri` command to `niri-session` while preserving commands
such as `niri msg` and `niri --version`.

On the first graphical login, a systemd user service installs Fedora's default
Niri keybindings and settings at `~/.config/niri/config.kdl`. That file is
managed by Bootsy and refreshed after image updates; put personal changes in
`~/.config/niri/local.kdl`, which is included without being overwritten.
`Mod+D` opens the themed DMS Spotlight launcher. Fedora's native Firefox
package and an enabled BlueZ Bluetooth stack are included so the optional
desktop is usable without first installing basic graphical hardware or
application support from the console. Flatpak is deliberately not part of the
server image.

## Troubleshooting

```sh
journalctl -u k3s.service
journalctl -u kubevirt-bootstrap.service
journalctl -u agent-substrate-bootstrap.service
journalctl -u docker-distribution.service
journalctl -u postgresql-bootstrap.service
journalctl -u postgresql.service
sudo k3s kubectl get pods -n kubevirt     # operator/virt-* components stuck/crashlooping
sudo k3s kubectl get pods -n ate-system   # Substrate control plane stuck/crashlooping
```

SELinux is set to `permissive` at build time on this flavor (K3s's CNI and
KubeVirt's device plugin need more than Fedora's default targeted policy
allows out of the box) — a deliberate, persisted setting, not something to
"fix" back to enforcing without also sorting out the required policy.
`bootsy-desktop` and `base` stay at Fedora's default `enforcing`.

The intended route back to enforcing is documented in
[`docs/selinux.md`](docs/selinux.md); it starts from collected AVCs and requires
cluster/VM lifecycle tests rather than loading broad generated allow rules.

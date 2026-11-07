<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="branding/bootsy-wordmark-dark.svg">
    <img src="branding/bootsy-wordmark.svg" alt="bootsy-linux" height="72">
  </picture>
</p>

# bootsy-linux

**Not a distro** — my personal configuration of Fedora's own
[bootc](https://containers.github.io/bootc/) image. Two Containerfiles,
`server` and `desktop`, layered on a shared `base` that's itself just
`quay.io/fedora/fedora-bootc:44` plus some `dnf install`s and config. No
separate package repository, no installer branding, no release cadence of
its own — it's Fedora underneath, start to finish, just built the way I
want it out of the box instead of configured by hand after the fact.
Everything is baked into the image at build time — a box needs no network
access on first boot to come up working, and SSH (`sshd.service`) is
enabled out of the box on both flavors.

Both flavors also include automatic weekly bootc update staging (with no
forced reboot), an SSH-only firewalld baseline where compatible, daily disk
capacity/NVMe checks, chrony, SMART tools, and a `bootsy-status` command that
summarizes the immutable image, pending deployment, failed units, and storage.
The server disables firewalld because K3s owns the CNI/packet-filter rules.

Descended from an earlier, more fragmented study,
[kubevirt-host-bootc-image](https://github.com/eelcoh/kubevirt-host-bootc-image)
— see [`CLAUDE.md`](CLAUDE.md) for what changed and why. This document is
about *using* the appliances once installed.

## Flavors

| Image | What it is |
|---|---|
| `ghcr.io/eelcoh/bootsy-linux/base` | Plain Fedora bootc + KVM/libvirt + zsh/chezmoi/dev tooling. No desktop, no Kubernetes. Not published/used standalone — the shared parent of both flavors below. |
| `ghcr.io/eelcoh/bootsy-linux/server` | base + K3s + KubeVirt + Agent Substrate + PostgreSQL, all in one image, plus a basic Niri+DankMaterialShell desktop for when a monitor's plugged in. Boots headless by default. See [`server/README.md`](server/README.md). |
| `ghcr.io/eelcoh/bootsy-linux/desktop` | base + Niri/DankMaterialShell (default) and COSMIC, switchable at login, plus a bluefin-dx-inspired developer experience layer (Homebrew, Docker, VS Code, mise, Flatpak). No Kubernetes. Boots to the login screen. |

Both Niri installations seed `~/.config/niri/config.kdl` from Fedora's
package default on the first graphical login, so the standard keybindings and
settings work immediately. Bootsy manages that file with chezmoi and refreshes
it after image updates. Put personal changes in `~/.config/niri/local.kdl`,
which the managed config includes but does not overwrite. `Mod+D` opens
DMS Spotlight rather than Fuzzel, and niri's focus ring and window corners
are rounded and shadowed rather than niri's stock square/flat look.
Firefox is installed natively on both images.
The desktop image also installs Zen Browser system-wide from Flathub and
configures it as the default browser ahead of Firefox; the server's
optional graphical session does not include Flatpak, so Firefox is its
only browser.

Bluetooth is explicitly provided by BlueZ and enabled from first boot on both
images. Pair devices from DMS Control Center or COSMIC Settings. This applies
to the installed OS; the separate Anaconda environment on generated installer
media controls whether Bluetooth input works during installation itself.

The original Bootsy wallpaper collection is installed at
`/usr/share/backgrounds/bootsy-linux`. DMS exposes it to Niri, and COSMIC
can select the same files from its wallpaper settings. The dark
`bootsy-zircon-flow.webp` artwork is the default in both sessions.

## Prerequisites

- A CPU with hardware virtualization (Intel VT-x / AMD-V) and `/dev/kvm`
  available — KVM/libvirt is in `base`, and `bootsy-server`'s KubeVirt runs
  VMs under emulation without it, which works but is very slow.
- For bare metal: BIOS/UEFI virtualization extensions enabled.

## Installing

Replace `<image>` below with `ghcr.io/eelcoh/bootsy-linux/server:latest` or
`ghcr.io/eelcoh/bootsy-linux/desktop:latest`.

### Onto an existing bootc/Fedora system

```sh
sudo bootc switch <image>
sudo systemctl reboot
```

This also works to move between `server` and `desktop` on a box you already
installed.

### Fresh bare metal / VM

Anaconda itself isn't part of the deployed appliance — `quay.io/fedora/fedora-bootc:44`
doesn't ship it. "Install with Anaconda" means building install *media* that
boots into Anaconda pointed at this image:

**Unattended, graphical progress (recommended)** — build an installer ISO
with [`bootc-image-builder`](https://github.com/osbuild/bootc-image-builder):

```sh
cat > config.toml <<'EOF'
[[customizations.user]]
name = "youruser"
password = "yourpassword"
groups = ["wheel"]
EOF

sudo podman run --rm -it --privileged \
  --pull=newer \
  --security-opt label=type:unconfined_t \
  -v ./config.toml:/config.toml:ro \
  -v ./output:/output \
  -v /var/lib/containers/storage:/var/lib/containers/storage \
  quay.io/centos-bootc/bootc-image-builder:latest \
  --type iso \
  --rootfs ext4 \
  <image>
```

`--rootfs` is required: plain `quay.io/fedora/fedora-bootc:44` ships no
`/usr/lib/bootc/install.toml`, so `bootc-image-builder` has no default
root-fs-type to fall back on. `config.toml` is also required: neither image
creates a login user or sets a root password on its own, so without a
`[[customizations.user]]` block the install completes with a system nothing
can log into.

**Hostname and timezone are not settable via plain `config.toml` this way.**
`bootc-image-builder`'s ISO path never reads a hostname, timezone, language,
or keyboard customization out of the blueprint — its own default kickstart
hardcodes `fedora`/UTC/`en_US.UTF-8`/`us` regardless of what's typed into
Anaconda or `config.toml`. The only thing that reliably works is supplying a
full custom kickstart body via `[customizations.installer.kickstart]`
instead (which is what `-n`/`-z` below do); otherwise set them after first
boot:

```sh
sudo hostnamectl set-hostname mybox
sudo timedatectl set-timezone Europe/Amsterdam
```

Swap `--type iso` for `--type qcow2` or `--type raw` for a disk image
instead of installer media.

[`scripts/make-installer-usb.sh`](scripts/make-installer-usb.sh) automates
the ISO build above and writes the result straight to a USB stick (defaults
to the `desktop` flavor). Add `-n HOSTNAME`/`-z TIMEZONE` to set those
per-install instead of leaving them at the defaults above:

```sh
sudo scripts/make-installer-usb.sh -d /dev/sdb -u eelco
sudo scripts/make-installer-usb.sh -d /dev/sdb -u eelco -i ghcr.io/eelcoh/bootsy-linux/server:latest
sudo scripts/make-installer-usb.sh -d /dev/sdb -u eelco -n mybox -z Europe/Amsterdam
```

The USB script requires Python 3.11+, OpenSSL (with SHA-512 crypt support),
system timezone data, util-linux (`findmnt`/`lsblk`), and Podman. Keep the entire
`scripts/lib/` directory alongside the script when copying it elsewhere.
Usernames must be non-root, lowercase Linux account names (1–32 characters);
hostnames must use valid DNS labels and timezones must be installed IANA names.
SSH key files must contain one OpenSSH public key; comments are discarded.

Passwords may contain quotes, backslashes, Unicode, and leading/trailing
whitespace. They must be a single nonempty line of at most 255 UTF-8 bytes,
without NUL or carriage returns. Input is preserved without shell whitespace
trimming. The script disables shell tracing before password entry and passes
the password only through stdin, not arguments or exported variables. Both
configuration paths store a random-salted SHA-512 crypt hash with 100,000 rounds;
the custom Kickstart path explicitly uses `--iscrypted`. TOML strings are escaped
and round-trip checked before building. Protect the resulting ISO/USB and build
outputs: a password hash still permits offline password guessing.

Before unmounting anything, it rejects partitions/mapped devices
as targets and protects the running system's root, boot, EFI, and separately
mounted `/usr`/`var` backing disks. It follows encrypted/LVM/RAID ancestry and
all Btrfs members, including bootc's composefs `/sysroot` layout. Unsupported or
incomplete storage discovery aborts rather than guessing. It checks again
immediately before writing and refuses a changed device identity. This does
not make other disks safe to erase: check the displayed target carefully and
do not disconnect or rearrange storage while the script runs.

**Scripted, via kickstart on a stock Fedora Anaconda ISO** — no custom image
build needed:

```
zerombr
clearpart --all --initlabel
autopart

lang en_US.UTF-8
keyboard us
timezone UTC --utc
rootpw --lock

bootc --source-imgref=registry:<image>
```

Boot the installer with `inst.ks=http://.../bootsy.ks` on the kernel command
line, or embed it in the ISO with `mkksiso`.

## First boot

### bootsy-server

Boots to a console (`multi-user.target`); K3s/KubeVirt/Agent Substrate all
come up automatically. Cluster reconciliation can require network access on
first and subsequent boots. See
[`server/README.md`](server/README.md) for `kubectl`/`virtctl` usage,
deploying workloads/VMs, and bringing up the bundled desktop on demand.

### bootsy-desktop

Boots straight to the graphical `dms-greeter` login screen. Log in and
choose Niri+DankMaterialShell or COSMIC. `alacritty` is the default terminal
for Niri (matches its own `Mod+T` keybind); COSMIC uses its own `cosmic-term`.

**Switching desktops**: log out, use the session chooser on the graphical
login screen, and select Niri or COSMIC before logging back in.

**Matching the login screen to your desktop**: `dms-greeter` ships with its
own generic theme until it's told to match yours — run this once after your
first login to sync your wallpaper and DMS theme into it:

```sh
sudo dms-greeter sync
```

On a multi-user system, every account after the first only needs
`dms-greeter sync --profile` (after being added to the `greeter` group —
see `dms-greeter`'s own docs at <https://danklinux.com/docs/dankgreeter>).

**Developer experience** (bluefin-dx-inspired): `brew` (Homebrew, extracted
to `/var/home/linuxbrew` on first boot by `brew-setup.service` — give it a
few seconds after your first login), `docker` (add yourself to the `docker`
group: `sudo usermod -aG docker $USER`, then re-login), `code` (VS Code),
`mise` (per-project toolchain versions — add `eval "$(mise activate zsh)"`
to your `~/.zshrc` to enable it, e.g. via chezmoi), `just` (task runner),
`ptyxis` (a distrobox-integrated terminal alongside alacritty), and
`flatpak` (Flathub and the default apps are installed on first boot by
`flatpak-bootstrap.service` — downloads can take several minutes).

**Flatpak provisioning and recovery:** the service installs Zen, Flatseal, and
Bazaar system-wide, skipping apps already present. It writes
`/var/lib/bootsy/flatpak-defaults-v1.complete` only after verifying all three.
If a download fails partway through, the next attempt resumes with the missing
apps rather than treating Zen alone as success. Each attempt is limited to
15 minutes; failures retry after 30 seconds, with at most three starts in an
hour. After resolving a network or repository problem, reset the retry limit
and try again:

```sh
sudo systemctl reset-failed flatpak-bootstrap.service
sudo systemctl start flatpak-bootstrap.service
```

After successful provisioning, the persistent marker prevents future boots
from reinstalling apps you deliberately remove. To explicitly reseed defaults,
stop the service, remove `/var/lib/bootsy/flatpak-defaults-v1.complete`, then run
the recovery commands above. Older images have no marker, so updating to this
version may reinstall missing defaults once. Future intentional default-set
changes must bump the marker version in both the script and service.

Every interactive shell also opens with a `fastfetch` banner (the Boxed
logo plus OS/kernel/CPU/memory info) — wired up in `base`, so it's on both
flavors.

If your dotfiles use Oh My Zsh's Candy theme, source
`/usr/share/bootsy/zsh/distrobox-prompt.zsh` after Oh My Zsh in `~/.zshrc` to
prepend the active Distrobox name without replacing Candy. See
[`docs/distrobox-prompt.md`](docs/distrobox-prompt.md).

The desktop additionally includes firmware/Thunderbolt/fingerprint/hybrid-GPU
and rotation support, power profiles, CUPS and driverless printing/scanning,
Nautilus, archive/image/PDF/text utilities, COSMIC Store, Flatseal, and
Bazaar (Flathub's app store).
Practical shortcuts and hardware notes live in
[`desktop/docs/keybindings.md`](desktop/docs/keybindings.md) and
[`desktop/docs/hardware.md`](desktop/docs/hardware.md).

SSH stays available on both flavors regardless of the boot target.

Images are tagged both `latest` and with an immutable source revision, which is
also visible through `bootsy-status`. See
[`docs/image-verification.md`](docs/image-verification.md) for the signing and
verification boundary; the exact workflow identity must be observed and pinned
before verification can be enforced safely on hosts.

## Troubleshooting

```sh
journalctl -u greetd.service  # bootsy-desktop: login screen not coming up
journalctl -u brew-setup.service   # bootsy-desktop: Homebrew not showing up after first boot
journalctl -u flatpak-bootstrap.service  # bootsy-desktop: Zen/Flatseal/Bazaar not showing up after first boot
journalctl --user -u vscode-dms-theme.service  # bootsy-desktop: VS Code's dynamic theme not installed after first login
```

See [`server/README.md`](server/README.md#troubleshooting) for
K3s/KubeVirt/Agent Substrate troubleshooting and server SELinux notes.
Both server and desktop currently use SELinux `permissive`; see the
Containerfiles for the respective K3s and greeter compatibility reasons.

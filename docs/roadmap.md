# Reliability and security roadmap

Based on the project review of 2026-11-03. Findings are tracked here until
implemented and validated. Static checks are not a substitute for booting an
image; runtime acceptance checks are listed separately below.

**Status:** R1–R7 are implemented with offline regression coverage. Image
builds, booted-system acceptance, and real installer/backup/cluster tests remain
outstanding; checked boxes indicate implementation, not deployment approval.

## Priority 1 — exposure, backups, and destructive operations

- [x] **R1: Restrict Cockpit to loopback.** Implemented with an offline
  configuration regression test; booted-image runtime acceptance remains pending. The server disables firewalld, so
  enabling the default Cockpit socket does not implement SSH-tunnel-only access.
  Add a socket drop-in that resets inherited listeners and binds IPv4/IPv6
  loopback explicitly. Add a configuration regression check. Runtime acceptance:
  `ss -ltnp` shows port 9090 only on loopback; an SSH tunnel works and a remote
  direct connection does not.
- [x] **R2: Export restic configuration.** Implemented with a passing offline
  subprocess-environment regression test; real backup/restore acceptance remains
  pending. The supplied backup example defines
  shell variables, but subprocesses do not inherit them. Export the required
  variables after validation. Test the script with stubbed external commands
  and verify both backup and retention receive the configured environment.
  Runtime acceptance: initialize a test repository, run the service, and restore
  a file from its snapshot.
- [x] **R3: Make installer disk protection fail closed.** Implemented a
  read-only Python helper using kernel device identities and complete backing
  chains, including encrypted/LVM/RAID, all Btrfs members, and bootc composefs
  `/sysroot`. Protects separate boot/EFI/usr/var mounts, rejects non-whole-disk
  targets and incomplete discovery, and rechecks identity before writing.
  Nineteen offline tests cover supported topologies and failure cases. Read-only
  checks on the development host accepted a separate disk and rejected its
  running-system disk. Full installer/VM validation remains pending; no physical
  disk writes were performed.

## Priority 2 — credentials and recoverable provisioning

- [x] **R4: Restrict the K3s administrative kubeconfig.** K3s now writes mode
  `0600`; only root shells get the administrator `KUBECONFIG` default. Ordinary
  users' scoped kubeconfigs are preserved, and the root-run health check selects
  the local cluster explicitly. Updated administration examples and existing
  installation migration instructions. Offline tests cover the install flag,
  root/non-root profile behavior, and the health subprocess environment.
  Booted-image acceptance remains pending: verify root ownership, denied reads
  as an ordinary account, administrator commands, and mode persistence after
  restart. Previously copied credentials are not revoked by this change.
- [x] **R5: Make cluster bootstraps recoverable.** Both services now reconcile
  on every start, regardless of namespace presence. KubeVirt waits for CRD
  establishment, operator rollout, the pinned observed version, and availability.
  Substrate regenerates/applies all generated CRDs and reruns the audited pinned
  installer, then checks workloads and Valkey initialization. Failed attempts
  retry after 30 seconds with bounded per-attempt timeouts. Offline tests execute
  the embedded scripts with stubs covering partial failures, repeated runs,
  readiness, and changed version pins. Documented network/startup costs, field
  ownership, upgrade/migration limits, and rollback risks. Runtime acceptance
  (including upstream installer behavior) still requires a booted K3s environment.
- [x] **R6: Serialize installer configuration safely.** Added a Python
  configuration generator that escapes and round-trip checks TOML and stores
  only salted SHA-512 crypt hashes (100,000 rounds); Kickstart uses `--iscrypted`.
  Passwords travel on stdin, with shell tracing/export disabled and whitespace
  preserved. Metadata and public SSH keys are validated before unmounting.
  Thirteen offline tests cover both configuration paths, quotes/backslashes,
  Unicode/whitespace, rejected multiline/NUL/oversized input, invalid metadata,
  secret transport, and hash verification against system libcrypt when available.
  Documented dependencies and supported input constraints. Actual ISO generation
  and installed-system login verification remain pending.
- [x] **R7: Recover partial Flatpak installs.** Replaced the Zen-only condition
  with a versioned completion marker, written after all three apps are verified.
  Retries skip installed apps and preserve deliberate removals after successful
  provisioning. Each attempt is limited to 15 minutes, with 30-second retries
  and a three-starts-per-hour cap. Nine offline tests cover partial failures,
  retry, existing apps, failed verification, and one-time completion semantics.
  Documented recovery, existing-image behavior, and marker-version maintenance.
  Real Flathub downloads and booted-system retry timing remain unverified.

## Validation strategy

- Keep `bash tests/smoke.sh` as the fast entry point used by CI.
- Add behavioral regression tests with isolated temporary files and stub tools;
  tests must not require root, network, or real disk writes.
- Build the base and both downstream images before deployment.
- Boot images to validate socket binding, first-boot recovery, permissions,
  backup/restore, and desktop provisioning.
- Do not mark runtime acceptance complete based only on text-presence tests.

# Releasing Freehand

## Required checks

Both the tag-triggered PyPI release and the manually triggered desktop release call
[the shared CI workflow](../.github/workflows/ci.yml) from the selected release commit. Publishing/packaging jobs
use `needs: checks`, so a failed or cancelled check prevents publication. They do not reuse a green result from a
different commit on `main`.

The shared checks include:

- one quick gate for Python lint, JavaScript/workflow syntax, CI contracts, documentation assets and package builds;
- non-browser tests on macOS and Linux, each on Python 3.10 and 3.14;
- real-browser tests on both macOS and Linux, on Python 3.10, in three deterministic shards per OS;
  Chrome is required, so a missing browser fails rather than silently skipping the suite;
- standard-library runtime imports on Python 3.9;
- installation through `install.sh` on Linux;
- a clean desktop `npm ci`, `npm audit` (`npm_audit.py`) including build dependencies, and
  `npm run test:build-deps` to exercise the patched build libraries, plus `npm run test:updates` for offline
  release discovery, installation guards, real updater architecture selection, metadata merging and draft protection;
- a final result that rejects failed, cancelled, missing or unexpectedly skipped checks.

Release callers always run the full shared checks, even for documentation-only release commits. The light path and
cancellation of superseded ordinary CI runs do not bypass or cancel a release caller's checks. See [CI](ci.md).

Desktop packaging does not repeat the entire source test suite after the shared checks succeed. Each native build
runner still installs and audits its own dependencies, exercises the build libraries, builds the self-contained CLI,
and runs that **built executable** with `--version` in an isolated home before creating the installers.
These checks use fake model providers; they do not need model API credentials. Real-provider compatibility checks
are a separate, optional nightly workflow and are not release gates.

## Desktop build dependencies

Use Node 22.12 or later, as required by the current Electron toolchain.

`desktop/package-lock.json` locks cross-spawn to a patched 7.x release for
[GHSA-ghv9-86vm-4v8m](https://github.com/advisories/GHSA-ghv9-86vm-4v8m).
The root `overrides` entry in `desktop/package.json` replaces only affected minimatch 7.x–11.0.0 dependencies with
patched 11.x for [GHSA-g3hv-75wg-m249](https://github.com/advisories/GHSA-g3hv-75wg-m249).
Older, unaffected minimatch majors are not overridden: their export shape differs from modern versions.

The minimatch override crosses a major version because patched 9.x/10.x releases are not currently available.
`npm run test:build-deps` checks electron-builder's actual inclusion/exclusion filters and the glob API used by
`@electron/universal`, plus cross-spawn argument handling. It also checks the build configuration against the
builder schema and validates deb/RPM package metadata through FPM. Run it after any dependency update. Remove
the override when the upstream consumers use patched versions themselves. Do not run `npm audit fix --force` blindly:
it can select a different electron-builder major and change packaging/signing behaviour.

`.github/scripts/npm_audit.py` runs `npm audit` and fails on every moderate or worse advisory except those in its
`ACCEPTED` table. An exception is only for an advisory whose range covers installed code that does not contain the
flaw and that no patched release or safe override can replace. It names the reviewed package versions and an expiry
date. Remove it as soon as the dependency can be updated.

Dependabot checks npm dependencies in `/desktop` weekly. To reproduce the dependency checks locally:

```sh
cd desktop
npm ci
python3 ../.github/scripts/npm_audit.py
npm run test:build-deps
npm run test:updates
```

## Platform targets

- CLI and web: macOS and Linux, including Linux under WSL2. Native Windows: **coming soon**.
- Desktop: macOS Apple Silicon/Intel and Linux x64; the release matrix uses native macOS runners and Ubuntu 24.04.
  Linux outputs are AppImage, deb and x86_64 RPM (for Fedora). The Ubuntu runner installs `rpm` and `xz-utils`
  for RPM packaging. All three formats are kept as workflow artifacts and, when `publish` is enabled, uploaded
  to the draft GitHub release. This does not create a dnf repository. Other Linux distributions are not tested
  by this matrix; Linux ARM64 desktop packages and WSL2 desktop GUI builds are not covered.
  Native Windows desktop: **coming soon**.

A configured workflow is not evidence that a signed installer has shipped. See
[desktop/README.md](../desktop/README.md) for signing, notarization and update-feed requirements.

## Before publishing

1. Confirm the applicable Microsoft open-source, security, third-party and branding approvals with the maintainers.
2. Review the release diff, update the changelog and keep CLI/runtime/desktop release versions aligned.
3. In repository settings, configure the PyPI trusted publisher for `release.yml` and the `pypi` environment;
   restrict release-tag creation and configure any required environment reviewers. These settings are not created
   by the workflow files.
4. For PyPI, push the matching `vX.Y.Z` tag only when publication is intended. The workflow re-runs the shared
   checks, verifies the tag against the package version, builds and publishes.
5. For desktop, select the intended release ref in **Desktop release (explicit)** and choose `channel=preview`
   (the default, includes GitHub prereleases) or `stable`. Leave `publish` false for an artifact-only build.
   macOS normally requires signing and notarization credentials. The explicit `allow_unsigned=true` exception is
   permitted only for previews; those Mac apps offer manual downloads, not automatic installation. Stable builds
   require a stable version and signed/notarized Mac artifacts. All builds require matching CLI/desktop versions.
6. With `publish=true`, each native builder still uses `--publish never`. Only after CI and all platforms succeed does
   one publishing job validate and merge the manifests, then create a draft for the selected commit. It combines
   Apple Silicon and Intel ZIP/DMG entries in `latest-mac.yml`, preserves all three Linux package types, and includes
   `SHA256SUMS-desktop.txt`. The draft's prerelease flag matches the chosen channel. No public release is overwritten.
   An existing draft is also refused: after investigating a partial upload, remove only that draft explicitly before
   retrying. An existing tag must resolve to the selected commit; never move a published tag to retry a build.
7. On clean target machines, verify installation, sign-in, a small task, interrupt/resume and uninstall. Before making
   the draft public, verify the signatures/notarization and perform the desktop update acceptance tests below.
   For RPM, use a clean Fedora x86_64 machine to install with dnf, query the installed version with
   `rpm -q freehand-desktop`, launch from the application menu, upgrade and remove with dnf (see the
   [RPM instructions](../desktop/README.md#install-the-rpm-on-fedora)).

Do not treat local partial test results or dependency-audit success as a substitute for the complete release checks.

## Freehand-local npm release

Publish the fork's `freehand-local` package from the tarball built at the verified release commit. During the 0.1.9
release, npm returned `401` with a valid token because a project `.npmrc` supplied a different registry credential.
`--userconfig` selects the user config file, and npm can still apply a higher-priority project config. An absolute
tarball path also leaves the working directory's config in effect. Run the identity check and publish in the same
temporary directory outside the checkout.
[npm configuration files](https://docs.npmjs.com/cli/v11/configuring-npm/npmrc/)

The tarball bundles the Neural Commits wheel from the tag and commit pinned in `scripts/build-npm.py`.
In the clean-install check, use an isolated home and a PATH without uv or Python. Run `freehand --version`
and `freehand memory status` to confirm uv, Python and the in-process adapter are provisioned from the npm package.

From the root of the verified checkout, set the release version and expected npm account below. Supply the token as
the exported `FREEHAND_NPM_PUBLISH_TOKEN` environment variable through your credential mechanism. The temporary
user config contains only the variable reference. Keep the token out of command arguments, shell history, and logs.

```sh
(
  set +x
  set -eu
  version=X.Y.Z
  expected_account=robit
  registry=https://registry.npmjs.org/
  : "${FREEHAND_NPM_PUBLISH_TOKEN:?Supply the npm publish token through the environment}"

  python3 scripts/build-npm.py
  tarball="$(pwd -P)/dist/freehand-local-$version.tgz"
  test -f "$tarball"
  publish_dir=$(mktemp -d /tmp/freehand-npm.XXXXXX)
  printf '%s\n' '//registry.npmjs.org/:_authToken=${FREEHAND_NPM_PUBLISH_TOKEN}' > "$publish_dir/npmrc"
  trap 'rm "$publish_dir/npmrc" && rmdir "$publish_dir"' EXIT
  cd "$publish_dir"

  account=$(npm whoami --registry "$registry" --userconfig "$publish_dir/npmrc")
  printf 'npm account: %s\n' "$account"
  test "$account" = "$expected_account"
  npm publish "$tarball" --tag latest --registry "$registry" --userconfig "$publish_dir/npmrc"
)
```

If authentication still fails in the isolated directory, check the registry and `npm whoami` result before
replacing credentials. If `whoami` returns the expected account and publication fails, check that account's write
access to `freehand-local` and the package's publishing policy. After publication, confirm the public `latest` tag
points to the release version and the registry's `dist.integrity` matches the tarball you published. Install the
public version into a temporary prefix and run `freehand --version`. If the version is listed but its tarball
returns a cached `404`, check the response's `Age` and `Cache-Control` and retry after that cache entry expires.

## Desktop update acceptance

The official feed is `microsoft/FreeHand` GitHub releases. The application stores its update channel explicitly;
plain numeric preview versions are not treated as stable automatically. Release discovery uses only public metadata
and never needs the user's GitHub or model credentials. After selecting a newer version, the native updater is pinned
to that release's metadata and assets. SHA-512 validation and native macOS signature verification remain enabled.

Before advertising automatic updates, test two consecutive signed builds with the same Developer ID identity:

1. Install the older build on clean Apple Silicon and Intel Macs; repeat Intel-to-Apple-Silicon selection under Rosetta.
   Check a preview release with a numeric version, and check that a stable client does not select a prerelease.
2. Download, choose **Later**, then check again. Confirm it offers installation without redownloading. Restart the app
   before a separate attempt and confirm cached download verification and explicit installation confirmation.
3. Try with a running turn and with an integrated terminal. Both must block installation; drafts must survive the
   eventual restart. Refused shutdowns, offline checks, damaged downloads and signature mismatches must not quit
   the app.
4. Install and confirm the new app **and bundled CLI** versions, service restart, and retained sessions/settings/drafts.
   Repeat on Linux x64 for AppImage and deb, including package-manager permission failure and service recovery.
   RPM clients should offer the matching RPM download for a manual dnf upgrade, not an AppImage or deb.
5. For an unsigned preview, confirm the button opens the correct architecture's official installer instead of native
   installation. Clearly label the manual-install requirement in the release notes.

The published 0.1.0/0.1.1 clients require a one-time manual installation of a release containing the new updater.
Repository code and offline tests cannot retroactively repair those binaries or prove a signed end-to-end upgrade.

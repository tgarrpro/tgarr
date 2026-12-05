# Maintainer release steps

tgarr's supported desktop installs use the same Linux containers as Linux installs. Windows
and macOS do not have separate application binaries: Windows uses WSL2 and
`install-tgarr.cmd`; macOS uses Colima and `install-tgarr-macos.zip`.

## Release sequence

1. Finish the release checks, including the real-device acceptance required for the change.
   Keep the private center out of this repository and out of every release.
2. On `main`, create and push the version tag, for example `v0.5.20`.
3. The `Build & Publish Docker Image` workflow builds the API and crawler for `linux/amd64`
   and `linux/arm64`, and publishes versioned images plus `latest` to GitHub Container
   Registry. Confirm that run succeeds before announcing the release.
4. Publish the GitHub Release for that tag. The `release assets` workflow copies
   `install-tgarr.cmd`, `install-tgarr-macos.zip`, and `tgarr-tv.apk` from the latest earlier
   release that contains them, then checks the public `releases/latest/download/...` URLs.
   Confirm that workflow succeeds and all three assets are attached before sharing the
   release.
5. Confirm that the release page and the `releases/latest` installer links resolve to the
   new version. Windows and macOS launchers fetch the installer and compose files at install
   time; `TGARR_VERSION` is available when an installation needs to pin a container version.

The build workflow does not create a GitHub Release by itself. A push to `main` publishes
the `edge` images for testing; it does not move the stable `latest` image. A version tag
publishes stable image tags. The release-assets workflow runs when the GitHub Release is
published and also checks the latest release daily.

## Platform acceptance

The scripts are shared across releases, but an installer being present is not evidence that
the operating system has been tested. Keep the platform status in
[`install/desktop.md`](install/desktop.md) accurate. In particular, macOS installation must
be exercised on a real Mac before describing it as verified.

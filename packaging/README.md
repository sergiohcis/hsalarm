# Packaging HSalarm as an RPM

## Build locally

1. Set up an rpmbuild tree (once):
   ```
   mkdir -p ~/rpmbuild/{SOURCES,SPECS}
   ```

2. Build the source tarball. Run this from the repo root
   (`/data/code/extra/HSalarm`) -- it lists exactly the files/dirs the
   spec needs (so dev-only cruft like `__pycache__` and `.claude/` is
   never included) and lays them under a `hsalarm-0.1.0/` prefix as
   `%setup -q` expects:
   ```
   VERSION=0.1.0
   tar --transform "s,^,hsalarm-${VERSION}/," \
       -czf ~/rpmbuild/SOURCES/hsalarm-${VERSION}.tar.gz \
       alarmd.py scheduler.py notifications.py audio.py tray.py config.py \
       alarms.json resources sounds LICENSE NOTICE packaging/hsalarmd.service
   ```
   Don't add a blanket `--exclude=packaging` here -- GNU tar's
   `--exclude` matches the pattern against every path component, so it
   would also silently drop the explicitly-listed
   `packaging/hsalarmd.service` entry.

3. Copy the spec and build:
   ```
   cp packaging/hsalarm.spec ~/rpmbuild/SPECS/
   rpmbuild -bb ~/rpmbuild/SPECS/hsalarm.spec
   ```
   Output lands at `~/rpmbuild/RPMS/noarch/hsalarm-0.1.0-1.<dist>.noarch.rpm`.

4. Sanity-check the file list before installing anywhere:
   ```
   rpm -qlp ~/rpmbuild/RPMS/noarch/hsalarm-0.1.0-1.*.noarch.rpm
   ```

5. Install and test in a scratch EL9 VM/container -- **not** this
   development machine, whose local `alarmd.service` already points at
   `/data/code/extra/HSalarm` directly (see the repo's `CLAUDE.md`).
   After `dnf install ./hsalarm-*.rpm`:
   ```
   systemctl --user daemon-reload
   systemctl --user enable --now hsalarmd.service
   journalctl --user -u hsalarmd.service -f
   ```

## Before publishing

- Bump `Version`/`Release` per your normal release process for each
  new build.

## Publishing to a repo people can `dnf install` from

**Recommended: Fedora COPR** (free, handles EL9 build roots + repo
metadata + GPG signing for you):

```
copr-cli create hsalarm --chroot epel-9-x86_64
copr-cli build hsalarm packaging/hsalarm.spec
```

End users then just run:
```
dnf copr enable <your-copr-username>/hsalarm
dnf install hsalarm
```

**Self-hosted alternative** (if you'd rather not use COPR): build the
RPM as above, drop it in a directory, run `createrepo_c` on that
directory, and serve it over plain HTTP/HTTPS (e.g. GitHub Pages, any
static host). Users add it with:
```
dnf config-manager --add-repo=https://<your-host>/hsalarm.repo
dnf install hsalarm
```
This path needs you to maintain the repo metadata and (optionally) a
signing key yourself -- COPR does both for you.

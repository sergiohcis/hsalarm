Name:           hsalarm
Version:        0.1.0
Release:        1%{?dist}
Summary:        Native GTK4 alarm clock daemon for GNOME/Wayland

License:        Apache-2.0
URL:            https://github.com/sergiohcis/hsalarm
Source0:        %{name}-%{version}.tar.gz

BuildArch:      noarch
Packager:       Sergio Hernandez <sergiohcis@gmail.com>
Vendor:         Hosanna Solutions LLC

Requires:       python3-gobject
Requires:       gtk4
Requires:       gstreamer1
Requires:       gstreamer1-plugins-base
Requires:       gstreamer1-plugins-good
Requires:       pipewire-gstreamer
Requires:       libnotify
Requires:       libayatana-appindicator-gtk3

%description
HSalarm is a native GTK4 alarm clock daemon for GNOME/Wayland, driven
entirely by the GLib main loop. It runs as a systemd --user service,
uses GStreamer for looped alarm sound playback, libnotify for popups,
and an AppIndicator-based tray icon.

NOTE: showing the tray icon requires the GNOME Shell extension
"AppIndicator and KStatusNotifierItem Support"
(gnome-shell-extension-appindicator) to be installed *and* enabled.
That extension is not available as an RPM on EL9/EPEL and cannot be
expressed as a package dependency here -- install it manually from
https://extensions.gnome.org, then log out and back in (new GNOME
Shell extensions are only picked up after a full Wayland session
restart).

%prep
%setup -q

%build
# Pure Python + data files -- nothing to compile.

%install
install -d %{buildroot}%{_datadir}/hsalarm/resources
install -d %{buildroot}%{_datadir}/hsalarm/sounds
install -d %{buildroot}%{_prefix}/lib/systemd/user

install -m 0644 alarmd.py scheduler.py notifications.py audio.py tray.py config.py alarms.json \
    %{buildroot}%{_datadir}/hsalarm/
install -m 0644 resources/*.svg %{buildroot}%{_datadir}/hsalarm/resources/
install -m 0644 sounds/*.wav %{buildroot}%{_datadir}/hsalarm/sounds/
install -m 0644 packaging/hsalarmd.service \
    %{buildroot}%{_prefix}/lib/systemd/user/hsalarmd.service

%files
%license LICENSE NOTICE
%{_datadir}/hsalarm/
%{_prefix}/lib/systemd/user/hsalarmd.service

%post
cat <<'MSG'
HSalarm installed. This is a systemd --user service -- enable/start it
as yourself (not root):

    systemctl --user daemon-reload
    systemctl --user enable --now hsalarmd.service

The tray icon requires the GNOME Shell extension "AppIndicator and
KStatusNotifierItem Support" to be installed and enabled:
https://extensions.gnome.org -- log out and back in after enabling it.
MSG

%postun
if [ "$1" -eq 0 ]; then
    echo "hsalarm removed. If it's still running for your user, disable it with:"
    echo "    systemctl --user disable --now hsalarmd.service"
fi

%changelog
* Fri Jul 24 2026 Sergio Hernandez <sergiohcis@gmail.com> - 0.1.0-1
- Initial RPM packaging

%global debug_package %{nil}
# These are already verified, built release binaries. Editing or stripping one
# invalidates its pinned digest. ELF dependencies are measured during staging.
%global __os_install_post %{nil}
%global __check_files %{nil}

Name:           shortforge
Version:        %{sf_version}
Release:        %{sf_release}%{?dist}
Summary:        ShortForge video library and editing studio
License:        LicenseRef-ShortForge AND AGPL-3.0-or-later AND GPL-3.0-or-later AND MIT AND BSD-3-Clause AND Apache-2.0 AND ISC AND OFL-1.1
ExclusiveArch:  x86_64
AutoReqProv:    no
Requires:       python(abi) = 3.15
Requires:       /usr/bin/python3.15, /usr/bin/secret-tool, /usr/bin/xdg-open
Requires:       ca-certificates, bubblewrap, zenity, xdg-utils
Requires:       fontconfig, libXcursor, libXi, libXrandr, libxkbcommon-x11, libwayland-client.so.0()(64bit), libwayland-cursor.so.0()(64bit), mesa-dri-drivers, mesa-libEGL
Recommends:     (oo7-daemon or gnome-keyring)
%include %{sf_requires}

%description
Collect videos, open your private library and edit clips on your desktop.
The ShortForge icon opens your usual browser. The local engine, dashboard
and native editor are ready to use after installation.

%install
cp -a "$SHORTFORGE_BUILD_PAYLOAD"/. "%{buildroot}"/

%files
%defattr(-,root,root,-)
%{_bindir}/shortforge
%{_libexecdir}/shortforge
%{_datadir}/applications/shortforge.desktop
%{_datadir}/icons/hicolor/scalable/apps/shortforge.svg
%{_datadir}/metainfo/io.github.Naeem001_rgb.ShortForge.metainfo.xml
%license %{_datadir}/licenses/shortforge

Name:           openmixer-potato
Version:        %{pkg_version}
Release:        1%{?dist_tag}
Summary:        OpenMixer Potato virtual audio mixer for Linux (PipeWire / PulseAudio)
License:        MIT
URL:            https://github.com/adi20110908/openmixer
BuildArch:      noarch

Requires:       python3 >= 3.9
Requires:       python3-tkinter
Requires:       python3-numpy
Requires:       python3-psutil
Requires:       pulseaudio-libs
Requires:       pulseaudio-utils
Recommends:     playerctl
Recommends:     pavucontrol
Recommends:     pipewire-utils

%description
OpenMixer Potato is a native virtual audio mixer console for Linux with 6
dedicated unidirectional PipeWire / PulseAudio virtual ports (OpenMixer Input,
Aux Input, VAIO3 Input + B1/B2/B3), live MPRIS2 media control, per-app volume
sliders, DSP FX (IntelliPan, 6-Band EQ, Comp, Gate, Denoiser, Reverb, Delay),
WAV recorder, and VBAN UDP network audio streaming.

%install
rm -rf %{buildroot}
mkdir -p %{buildroot}/usr/bin
mkdir -p %{buildroot}/usr/share/openmixer-potato/src
mkdir -p %{buildroot}/usr/share/openmixer-potato/assets
mkdir -p %{buildroot}/usr/share/openmixer-potato/pipewire
mkdir -p %{buildroot}/usr/share/applications
mkdir -p %{buildroot}/usr/share/icons/hicolor/256x256/apps
mkdir -p %{buildroot}/usr/share/icons/hicolor/64x64/apps

cp %{src_linux}/main.py %{buildroot}/usr/share/openmixer-potato/main.py
cp %{src_linux}/src/*.py %{buildroot}/usr/share/openmixer-potato/src/
cp %{src_linux}/assets/openmixer.png %{buildroot}/usr/share/openmixer-potato/assets/openmixer.png
cp %{src_linux}/assets/openmixer-64.png %{buildroot}/usr/share/openmixer-potato/assets/openmixer-64.png
cp %{src_linux}/packaging/99-openmixer-potato.conf %{buildroot}/usr/share/openmixer-potato/pipewire/99-openmixer-potato.conf
cp %{src_linux}/packaging/openmixer-potato.desktop %{buildroot}/usr/share/applications/openmixer-potato.desktop
cp %{src_linux}/assets/openmixer.png %{buildroot}/usr/share/icons/hicolor/256x256/apps/openmixer-potato.png
cp %{src_linux}/assets/openmixer-64.png %{buildroot}/usr/share/icons/hicolor/64x64/apps/openmixer-potato.png

cat > %{buildroot}/usr/bin/openmixer-potato << 'EOF'
#!/usr/bin/env bash
exec python3 /usr/share/openmixer-potato/main.py "$@"
EOF
chmod 0755 %{buildroot}/usr/bin/openmixer-potato

%files
%attr(0755, root, root) /usr/bin/openmixer-potato
/usr/share/openmixer-potato/
/usr/share/applications/openmixer-potato.desktop
/usr/share/icons/hicolor/256x256/apps/openmixer-potato.png
/usr/share/icons/hicolor/64x64/apps/openmixer-potato.png

%post
update-desktop-database /usr/share/applications >/dev/null 2>&1 || :
gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || :

%postun
update-desktop-database /usr/share/applications >/dev/null 2>&1 || :
gtk-update-icon-cache -q -t -f /usr/share/icons/hicolor >/dev/null 2>&1 || :

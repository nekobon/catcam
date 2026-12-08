Cat camera (Raspberry Pi 5 + USB Arducam)

The user prefers answers in Japanese. Code, comments, commit messages and docs can be in English.
Goal

A camera that watches the user's cat(s) while the family is away. Built from scratch in Python (no off-the-shelf NVR such as motionEye or Frigate; the user does not want stale/unmaintained open source for security reasons). Requirements:

    Live view from an Android phone (Firefox is the main browser; Chrome failed on plain http, probably HTTPS-First).
    Short saved clips of motion events, browsable and playable from the phone.
    No notifications / push alerts.
    Develop and test on the user's Ubuntu machine with the real camera, then move to the Pi.

Hardware and current state

    Camera: Arducam UC-A53 (USB 2.0, UVC, OV2710-class 1080p sensor, automatic IR-cut switching, 850nm IR LEDs for night). Check real formats with v4l2-ctl -d /dev/videoN --list-formats-ext (expect MJPG at 1280x720 and 1920x1080).
    Pi: Raspberry Pi 5, Raspberry Pi OS 64-bit on a 32GB SD card. 16GB RAM, Debian 13 (trixie) based Raspberry Pi OS, Python 3.13, ffmpeg 7.1 preinstalled. Hostname familypi, user yu (sudo NEEDS yu's password: the passwordless sudo seen at first was only the first-boot wizard's temporary grant and vanished after reboot; keep it that way; run sudo steps with ssh -t so the user can type the password; yu is in group adm so journalctl works without sudo), Tailscale IP 100.69.149.49; SSH key login from the dev machine works (ssh yu@100.69.149.49). Wired Ethernet: Wi-Fi was unusable (signal ~50, heavy packet loss even with power save off), so the Pi is on a LAN cable. The Pi's keyboard is tiny: never ask the user to type long commands on the Pi; do everything over SSH. The Pi 5 has no hardware H.264 encoder, so encode with ffmpeg on the CPU, or avoid re-encoding when the camera already gives MJPEG/H.264.
    To enable SSH on the Pi: sudo raspi-config -> Interface Options -> SSH -> Yes; hostname -I for the IP; from the dev machine ssh-copy-id -i ~/.ssh/id_ed25519.pub USER@IP (an ed25519 key exists on the dev machine).
    Hosted VM midori.coloc.systems (Debian 13, 1 vCPU, 2GB RAM, 12GB disk): reachable over Tailscale only (ufw: deny incoming except tailscale0); admin user with passwordless sudo. Later use: backup target for clips. Do not run heavy processing there.
    The user is on Android. Phone access is via the Tailscale Android app.

Dev machine constraints (Ubuntu 24.04)

The user has had repeated NVIDIA/kernel breakage and does not want it touched while working: do not run apt autoremove, do not touch NVIDIA or kernel packages, avoid rebooting. There are half-configured NVIDIA module packages for kernel 7.0.0-44 left over from an unrelated install; leave them alone. apt install may print errors about them even when the requested package installed fine; verify by checking the installed package.
Architecture (single Python process on the Pi)

    Capture: OpenCV (or V4L2/ffmpeg) reads MJPG 1280x720 at ~12 fps. Keep only the latest frame for live view; drop stale frames.
    Ring buffer of the last ~5 s of frames so clips start before the motion.
    Motion detection: downscale, grayscale, blur, background difference. Trigger on changed-area threshold plus minimum consecutive frames, with cooldown. Handle the IR day/night switch: when overall brightness/colour jumps, rebuild the background and suppress detection for a few seconds. Support an optional ignore-mask for areas like fans or curtains.
    Recording: pipe frames to ffmpeg to produce H.264 mp4 with +faststart. Extend while motion continues; stop after ~10 s of no movement (smaller movement keeps a running clip going); max 5 min per clip; no gap: the next clip starts immediately (its pre-roll does not overlap the previous clip). A 30 s gap delayed recording noticeably in testing. Save a thumbnail and event metadata per clip.
    Storage: date-based folders; "Keep" (★ in the clips page) writes an empty HHMMSS.keep marker and retention never deletes kept clips (they still count toward the cap; later, prefer them in the midori backup). Delete button (DELETE /api/clips/DAY/CLIP, with a confirm dialog) removes a clip; kept clips must be unkept first (409). On the Pi, a size cap only (20GB default; 10GB on the 32GB SD card via --max-gb), oldest deleted first. No age limit by default (user request 2026-12-03); --retention-days N adds one.
    Long-term archive: the user wants to keep ALL clips for 2 months. Copy every clip to midori over Tailscale (rsync, Pi pushes); midori keeps 60 days. midori's 12GB disk is probably too small for 2 months (rough estimate ~300MB/day, unverified until real cat footage); check its free space and grow the disk if needed. Never let backup fill midori's root disk: keep a size safety cap there too.
    Web server (small, maintained framework such as FastAPI + uvicorn): live page, MJPEG stream, event list, mp4 serving with HTTP Range support, a health endpoint. Simple login. Installable as a home-screen shortcut on Android.
    Input abstraction: the capture source can be a live camera or a video file, so detection can be tuned repeatedly on recorded footage (record real night footage first).

Security requirements

    Listen only on the Tailscale interface (or localhost behind tailscale serve). Never expose a port to the internet; never port-forward the router. On the Pi, ufw: deny incoming except tailscale0.
    Run the service as a dedicated non-sudo user with systemd hardening (NoNewPrivileges, ProtectSystem, PrivateTmp, restricted write paths).
    Minimal dependencies from actively maintained projects only. Before adding a dependency, check latest release date and known advisories. Pin versions (with hashes if practical) and run pip-audit regularly.
    Enable automatic security updates on the Pi (unattended-upgrades).
    No third-party push/notification services; the Pi's only outbound traffic should be Tailscale and OS updates (plus later the backup to midori over Tailscale).

Build order

    Dev machine: venv, find the camera (v4l2-ctl --list-devices; the laptop webcam may take /dev/video0), show a live view in the browser.
    Motion detection + pre-roll clip recording. Record and save real day and night footage for tuning.
    Event list, thumbnails, retention cleanup, login.
    Move to the Pi (git or rsync), systemd service, Tailscale + ufw, hardening. DONE 2026-11-26:
        deploy/deploy.sh rsyncs the repo to /opt/nekocam (root-owned), installs the venv there and restarts the service; deploy/nekocam.service is the hardened unit (user nekocam, data in /var/lib/nekocam, systemd-analyze security 3.1); settings in /etc/default/nekocam (NEKOCAM_ARGS="--host 100.69.149.49 --max-gb 10").
        ufw: deny incoming except tailscale0 and 41641/udp (Tailscale direct). unattended-upgrades: Debian + Debian-Security + Raspberry Pi Foundation + Tailscale origins; no automatic reboot.
        Wi-Fi power save is still only off until reboot (not persisted); the Pi is on Ethernet anyway.
    Tune on real night footage (IR switch, IR glare from windows/mirrors, cat eye reflections).
    Family access: share familypi via Tailscale node sharing (single-use links, one per person; never "Reusable link"; check accepted emails in the Share dialog). The user decided (2026-11-26) not to add an ACL limiting shared users to port 8080 for now; if asked again, replace the default {"src":["*"],"dst":["*:*"]} rule with autogroup:member -> *:* plus autogroup:shared -> 100.69.149.49:8080. SSH password login on the Pi is still enabled.
    Planned cameras (decided 2026-12-03): on familypi, a plain USB webcam (UVC, MJPEG 720p) for the current room with lights on 24/7, plus the existing Arducam moved to a darker neighbouring room over an active USB 2.0 extension (repeater). Needs multi-camera support: one nekocam instance per camera (own port, data dir, camera name), same password. A far-room Pi 5 4GB was also discussed (Raspberry Pi OS Lite, set up via Imager + SSH script). Watch Pi USB power (3A supply caps USB ports) once both cameras are connected.
    Multi-camera DONE 2026-12-07: extra cameras run as nekocam@NAME (deploy/nekocam@.service; settings in /etc/default/nekocam-NAME; clips in /var/lib/nekocam/NAME; --auth-dir /var/lib/nekocam shares the login, needed because browsers share cookies across ports). --name sets the page title, --link NAME=URL adds header links between cameras (names must be one word: systemd splits $NEKOCAM_ARGS on spaces). familypi: Arducam (via repeater) on 8080 "Arducam" 10GB; Logitech C920 on 8081 "Webcam" 5GB (32GB SD has ~8GB free). deploy.sh restarts nekocam plus every enabled nekocam@*.
    Later: backup clips to midori over Tailscale, watchdog/auto-restart, temperature and disk logging, maybe a USB SSD for recordings to spare the SD card.

Defaults (adjustable)

Camera controls are applied with v4l2-ctl before each ffmpeg start (--ctrl NAME=INT, repeatable); default power_line_frequency=2 (60 Hz, US mains): the 50 Hz factory setting caused visible flicker bands, confirmed fixed 2026-12-01. The IR-cut / night LED switch is automatic in the camera and not controllable.

1280x720, 12 fps; 5 s pre-roll, 10 s post-roll, 300 s max clip, 0 s gap; start at 0.2% changed area, keep going at 0.1% (hysteresis added 2026-12-03 because a settled cat grooming split one event into many 10-15 s clips; lowered from 0.5%/0.2% on 2026-12-04 because three cats walking around peaked at 0.4% and were never recorded). The log has area percentiles every 10 min ("area % last 10 min") for tuning without footage; retention: size cap 20GB, no age limit.
Working style

Explain choices briefly, keep changes small, and ask before installing system packages or changing system config on the dev machine.

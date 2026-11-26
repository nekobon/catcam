#!/bin/sh
# Record raw camera footage for tuning the detector offline.
# Stop the nekocam server first (the camera can only be opened once).
# Usage: tools/record_footage.sh [minutes] [name]   -> footage/NAME.mp4
set -eu
MIN=${1:-10}
NAME=${2:-$(date +%Y%m%d-%H%M%S)}
CAM=${CAM:-/dev/v4l/by-id/usb-Arducam_Technology_Co.__Ltd._USB_Camera_SN0001-video-index0}
mkdir -p footage
exec ffmpeg -hide_banner -loglevel warning -stats -f v4l2 -input_format mjpeg \
  -video_size 1280x720 -i "$CAM" -t "$((MIN * 60))" -vf fps=12 \
  -c:v libx264 -preset veryfast -crf 23 -pix_fmt yuv420p -movflags +faststart \
  "footage/$NAME.mp4"

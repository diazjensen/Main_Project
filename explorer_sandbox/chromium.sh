#!/bin/sh
# Starts Chromium with the gateway as its only way to the network, also for localhost addresses.
exec /ms-playwright/chromium-*/chrome-linux*/chrome \
  --proxy-server="$PROXY_URL" --proxy-bypass-list="<-loopback>" "$@"

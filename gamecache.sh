#!/bin/bash
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 kadafi916 and Claude (Anthropic). See LICENSE.
# gamecache: SD card copies of the games you play from the network share.
# Settings: /media/fat/Scripts/gamecache.ini   Log: /tmp/gamecache.log
exec python3 /media/fat/Scripts/.config/gamecache/gamecache.py "$@"

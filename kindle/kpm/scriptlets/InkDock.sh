#!/bin/sh
# Name: InkDock
# Author: inkdock
# DontUseFBInk
# Installed by the InkDock KPM package. Starts the one watcher that picks the right dashboard by itself: plug the cable into the PC
# and you get the PC stats, plug it into the Mac and you get the calendar. Swipe down from the top-center of a dashboard for the menu.
# Runs until the Kindle reboots (then tap this once more).
exec /var/local/kmc/bin/kpm launch inkdock

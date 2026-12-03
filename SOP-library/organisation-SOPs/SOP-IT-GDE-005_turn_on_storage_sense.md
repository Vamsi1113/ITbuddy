---
sop_id: SOP-IT-GDE-005
title: Turn on Storage Sense to free disk space automatically
version: "1.0"
effective_date: 2026-12-01
owner: End User Computing
odc: all
department: all
access_groups: []
status: approved
---
# Turn on Storage Sense to free disk space automatically

## Purpose
Storage Sense frees disk space on its own by removing temporary files and old Recycle Bin items. It follows the
housekeeping rules in SOP-IT-HSK-002 and keeps the C: drive below 85 % used.

## Who can do it yourself
Everyone on a company PC or virtual desktop.

## Before you start
Anything in the Recycle Bin older than the period you choose will be deleted for good. Restore files you still need first.

## Steps
1. Open Settings → System → **Storage** (Tobi can open it).
2. Switch **Storage Sense** to **On**.
3. Click **Storage Sense** (the arrow next to the switch) to open its options.
4. Tick **Keep Windows running smoothly by automatically cleaning up temporary system and app files**.
5. Switch on **Automatic User content cleanup**.
6. Set **Run Storage Sense** to **Every week**.
7. Set **Delete files in my recycle bin if they have been there for over** to **30 days**.
8. Leave **Delete files in my Downloads folder** at **Never**, unless you keep nothing there.
9. Optional: click **Run Storage Sense now** to free space straight away.

## What Tobi does
Tobi opens the page and tells you each next step as the page changes. To free space right away Tobi can also clean
the approved temp folders for you (ask "my disk is full").

## Call IT when
The C: drive stays above 90 % used after Storage Sense has run, or the Storage page says the setting is managed by
your organisation.

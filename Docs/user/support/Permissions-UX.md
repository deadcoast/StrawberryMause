# Permissions UX

## Current behavior

See [Installation and Permissions](../Installation-Permissions.md) for the actual
Windows/macOS workflow. Capture denial and native output failures are explicit.
macOS uses Input Monitoring for passive capture and Accessibility for playback.
The current overlay does not need Screen Recording access.

## Retained flow design

The original design specified distinct not-requested, pending, granted, and denied
states; inline explanations; request buttons and System Settings deep links;
change detection and relaunch guidance. These remain design intent where the
current implementation has only an error message and manual steps.

Earlier Screen Recording requests concerned broader screen-context ambitions.
They do not authorize or imply screenshot collection by the present app. Record
implementation and native acceptance in PACER before presenting such a flow as
available to users.

[Security and privacy](Security-Privacy.md)

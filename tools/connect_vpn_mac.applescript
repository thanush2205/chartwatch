-- Uses the portal already selected in GlobalProtect (expected: vpn.example.org).
-- Clicks Connect once, then leaves authentication/OTP to the user.
-- Run: osascript tools/connect_vpn_mac.applescript

on matchingButton(appProcess, wantedName)
    tell application "System Events"
        repeat with appWindow in windows of appProcess
            try
                set controls to entire contents of appWindow
                repeat with controlItem in controls
                    try
                        if role of controlItem is "AXButton" and enabled of controlItem then
                            if name of controlItem is wantedName then return contents of controlItem
                        end if
                    end try
                end repeat
            end try
        end repeat
    end tell
    return missing value
end matchingButton

do shell script "/usr/bin/open -a GlobalProtect"
delay 1

tell application "System Events"
    if not UI elements enabled then error "Enable Accessibility for the app running this script (for example Terminal) in System Settings > Privacy & Security > Accessibility, then retry."
end tell

set openedMenu to false
repeat 20 times
    tell application "System Events"
        set candidates to application processes whose bundle identifier is "com.paloaltonetworks.GlobalProtect.client"
        if (count of candidates) is 0 then
            set candidates to application processes whose name is "PanGPA"
        end if
    end tell
    if (count of candidates) > 0 then
        set appProcess to item 1 of candidates
        if my matchingButton(appProcess, "Disconnect") is not missing value then
            return "VPN appears connected already (Disconnect is available). Nothing changed."
        end if
        set connectButton to my matchingButton(appProcess, "Connect")
        if connectButton is not missing value then
            tell application "System Events" to click connectButton
            return "Connect clicked. Complete the GlobalProtect or browser login and OTP manually. Check GlobalProtect shows Connected before running validation."
        end if
        -- Menu-bar apps may not expose their status panel after activation.
        -- Open only this app's status item, once; never use screen coordinates.
        if not openedMenu then
            set openedMenu to true
            tell application "System Events"
                try
                    tell appProcess
                        if exists menu bar 2 then click menu bar item 1 of menu bar 2
                    end tell
                end try
            end tell
        end if
    end if
    delay 0.5
end repeat

error "No enabled Connect button was found. GlobalProtect may already be connecting, showing login/OTP, or using different controls. Complete any visible login prompt; otherwise check the selected portal is vpn.example.org. No connection success is assumed."

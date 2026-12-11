; Statspad's additions to Tauri's NSIS installer (tauri.conf.json: bundle.windows.nsis.installerHooks).
;
; Install:   stop a running Statspad first (tray app and server), clear the old server files, add the `statspad`
;            command to the user's PATH, and ask once whether Statspad should start at sign-in.
; Uninstall: stop Statspad, turn off "Start at sign-in", remove the PATH entry; when the person ticked "Delete the
;            application data", `statspad purge` removes %APPDATA%\Statspad and the "Statspad" keychain entries.
;            Without the tick both stay, so a reinstall finds its settings and paired screens.
; An update (/UPDATE, run by the tray's updater) keeps everything: no question, no autostart or data changes.

!include LogicLib.nsh
!include FileFunc.nsh

; Ask a running Statspad to quit, then wait (up to 20 s) until its program files are free.
!macro StatspadQuit
  Push $0
  Push $1
  Push $2
  ${If} ${FileExists} "$INSTDIR\statspad-app.exe"
    ExecWait '"$INSTDIR\statspad-app.exe" --quit'
  ${EndIf}
  StrCpy $1 0
  ${Do}
    StrCpy $2 0
    ${If} ${FileExists} "$INSTDIR\statspad-app.exe"
      ClearErrors
      FileOpen $0 "$INSTDIR\statspad-app.exe" a
      ${If} ${Errors}
        StrCpy $2 1
      ${Else}
        FileClose $0
      ${EndIf}
    ${EndIf}
    ${If} ${FileExists} "$INSTDIR\server\statspad.exe"
      ClearErrors
      FileOpen $0 "$INSTDIR\server\statspad.exe" a
      ${If} ${Errors}
        StrCpy $2 1
      ${Else}
        FileClose $0
      ${EndIf}
    ${EndIf}
    ${If} $2 = 0
    ${OrIf} $1 >= 100
      ${Break}
    ${EndIf}
    Sleep 200
    IntOp $1 $1 + 1
  ${Loop}
  Pop $2
  Pop $1
  Pop $0
!macroend

!macro NSIS_HOOK_PREINSTALL
  !insertmacro StatspadQuit
  ; an upgrade must not keep files the new server no longer has. Only ever our own server folder: $INSTDIR is set,
  ; isn't a drive's root, and its server folder holds Statspad's server (the marker), as the uninstaller checks.
  Push $0
  StrLen $0 "$INSTDIR"
  ${If} $0 > 3
  ${AndIf} ${FileExists} "$INSTDIR\server\statspad.exe"
  ${AndIf} ${FileExists} "$INSTDIR\server\_internal\*.*"
    RMDir /r "$INSTDIR\server"
  ${EndIf}
  Pop $0
!macroend

!macro NSIS_HOOK_POSTINSTALL
  Push $0
  nsExec::ExecToLog '"$INSTDIR\server\statspad.exe" path add'
  Pop $0
  ${If} $UpdateMode <> 1
    ClearErrors
    ${GetOptions} $CMDLINE "/NOAUTOSTART" $0
    ${If} ${Errors}
      MessageBox MB_YESNO|MB_ICONQUESTION "Start Statspad when you sign in?$\r$\n$\r$\nIt then waits in the notification area for your iPad. You can change this later in its menu (Start at sign-in)." /SD IDYES IDNO statspad_no_autostart
      ExecWait '"$INSTDIR\statspad-app.exe" --autostart on'
      statspad_no_autostart:
    ${EndIf}
  ${EndIf}
  Pop $0
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro StatspadQuit
  ${If} $UpdateMode <> 1
    Push $0
    ExecWait '"$INSTDIR\statspad-app.exe" --autostart off'
    ${If} $DeleteAppDataCheckboxState = 1
      nsExec::ExecToLog '"$INSTDIR\server\statspad.exe" purge --yes'
      Pop $0
      ${If} $0 <> 0
        MessageBox MB_OK|MB_ICONEXCLAMATION "Statspad couldn't remove all of its data. Delete the folder %APPDATA%\Statspad yourself, and the $\"Statspad$\" entries in Windows Credential Manager." /SD IDOK
      ${EndIf}
    ${EndIf}
    nsExec::ExecToLog '"$INSTDIR\server\statspad.exe" path remove'
    Pop $0
    Pop $0
  ${EndIf}
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  ${If} $UpdateMode <> 1
    ; "Start at sign-in" also leaves an on/off flag here (the uninstaller itself removes the Run value)
    DeleteRegValue HKCU "Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run" "Statspad"
  ${EndIf}
!macroend

; The installer hooks of the local test identity "Statspad Dev" (packaging/dev-identity.json, build.ps1 -DevIdentity).
;
; A test build installs next to the real Statspad on the same PC and must share nothing with it: its own folder
; (%LOCALAPPDATA%\Statspad Dev, from the product name), its own data (%APPDATA%\Statspad Dev, set by the tray app),
; port 8797, no keychain. So, unlike nsis/hooks.nsh, these hooks:
;   - never add or remove the `statspad` command on PATH (that entry belongs to the real install);
;   - never ask about or change "Start at sign-in" (the Run value "Statspad" belongs to the real install);
;   - never run `statspad purge` (it removes %APPDATA%\Statspad and the "Statspad" keychain entries).
; Uninstall with "Delete the application data" ticked removes only the literal folder %APPDATA%\Statspad Dev.

!include LogicLib.nsh

!define DEV_APP "statspad-dev-app.exe"
!define DEV_DATA "$APPDATA\Statspad Dev"

; Ask a running Statspad Dev to quit, then wait (up to 20 s) until its program files are free.
!macro StatspadDevQuit
  Push $0
  Push $1
  Push $2
  ${If} ${FileExists} "$INSTDIR\${DEV_APP}"
    ExecWait '"$INSTDIR\${DEV_APP}" --quit'
  ${EndIf}
  StrCpy $1 0
  ${Do}
    StrCpy $2 0
    ${If} ${FileExists} "$INSTDIR\${DEV_APP}"
      ClearErrors
      FileOpen $0 "$INSTDIR\${DEV_APP}" a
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
  !insertmacro StatspadDevQuit
  ; the same guarded server-folder cleanup as the real installer: only our own server folder, never a drive's root
  Push $0
  StrLen $0 "$INSTDIR"
  ${If} $0 > 3
  ${AndIf} ${FileExists} "$INSTDIR\${DEV_APP}"
  ${AndIf} ${FileExists} "$INSTDIR\server\statspad.exe"
  ${AndIf} ${FileExists} "$INSTDIR\server\_internal\*.*"
    RMDir /r "$INSTDIR\server"
  ${EndIf}
  Pop $0
!macroend

!macro NSIS_HOOK_POSTINSTALL
  ; nothing: no PATH entry, no autostart question
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro StatspadDevQuit
  ${If} $UpdateMode <> 1
  ${AndIf} $DeleteAppDataCheckboxState = 1
    ; the literal test folder only; its secrets live in it (no keychain), so nothing else is left behind
    ${If} ${FileExists} "${DEV_DATA}\*.*"
      RMDir /r "${DEV_DATA}"
    ${EndIf}
  ${EndIf}
!macroend

!macro NSIS_HOOK_POSTUNINSTALL
  ; nothing: the Run and StartupApproved values named "Statspad" belong to the real install
!macroend

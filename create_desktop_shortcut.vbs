' One-click helper to create Desktop & Start Menu shortcuts for Airlock.exe
Option Explicit

Dim fso, shell, repoDir, exePath, iconPath, desktopDir, startMenuDir
Dim desktopLnk, startLnk

Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")

repoDir = fso.GetParentFolderName(WScript.ScriptFullName)
exePath = repoDir & "\dist\Airlock\Airlock.exe"
iconPath = repoDir & "\assets\airlock.ico"

If Not fso.FileExists(exePath) Then
    MsgBox "Airlock.exe was not found at:" & vbCrLf & exePath & vbCrLf & vbCrLf & _
           "Please run build_exe.bat first.", vbExclamation, "Airlock Shortcut Creator"
    WScript.Quit 1
End If

desktopDir = shell.SpecialFolders("Desktop")
startMenuDir = shell.SpecialFolders("Programs")

Set desktopLnk = shell.CreateShortcut(desktopDir & "\Airlock.lnk")
desktopLnk.TargetPath = exePath
desktopLnk.WorkingDirectory = repoDir & "\dist\Airlock"
desktopLnk.Description = "Airlock — Website & Application Focus Blocker"
If fso.FileExists(iconPath) Then
    desktopLnk.IconLocation = iconPath & ",0"
Else
    desktopLnk.IconLocation = exePath & ",0"
End If
desktopLnk.Save

Set startLnk = shell.CreateShortcut(startMenuDir & "\Airlock.lnk")
startLnk.TargetPath = exePath
startLnk.WorkingDirectory = repoDir & "\dist\Airlock"
startLnk.Description = "Airlock — Website & Application Focus Blocker"
If fso.FileExists(iconPath) Then
    startLnk.IconLocation = iconPath & ",0"
Else
    startLnk.IconLocation = exePath & ",0"
End If
startLnk.Save

If WScript.Arguments.Count = 0 Then
    MsgBox "Airlock shortcuts created on your Desktop and Start Menu!", vbInformation, "Airlock"
End If

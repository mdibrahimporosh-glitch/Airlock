@echo off
echo [Airlock] Resetting Windows HKCU Internet Proxy settings (ProxyEnable=0)...
reg add "HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings" /v ProxyEnable /t REG_DWORD /d 0 /f
reg delete "HKCU\Software\Microsoft\Windows\CurrentVersion\Internet Settings" /v ProxyServer /f >nul 2>&1
powershell -NoProfile -ExecutionPolicy Bypass -Command "$sig = '[DllImport(\"wininet.dll\", SetLastError=true)] public static extern bool InternetSetOption(IntPtr h, int o, IntPtr b, int l);'; $t = Add-Type -MemberDefinition $sig -Name WinInet -Namespace AirlockRestore -PassThru; [void]$t::InternetSetOption([IntPtr]::Zero, 39, [IntPtr]::Zero, 0); [void]$t::InternetSetOption([IntPtr]::Zero, 37, [IntPtr]::Zero, 0)" >nul 2>&1
echo [Airlock] Windows Internet proxy disabled successfully.

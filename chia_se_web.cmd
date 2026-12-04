@echo off
setlocal
title Chia se Web ra Internet - Cloudflare Tunnel

set "CF_EXE=C:\Program Files (x86)\cloudflared\cloudflared.exe"
if not exist "%CF_EXE%" (
    where cloudflared >nul 2>nul
    if errorlevel 1 (
        echo [LOI] Khong tim thay cloudflared.exe!
        pause
        exit /b 1
    )
    set "CF_EXE=cloudflared"
)

cls
echo ============================================================
echo           CHIA SE WEB RA INTERNET QUA CLOUDFLARE
echo ============================================================
echo.
echo Ban muon chia se trang nao ra Internet?
echo.
echo  [1] Cong 8765 - Trang QuickCode va Bang dieu khien Bot
echo  [2] Cong 5000 - Giao dien Web OCR doc anh
echo  [3] Tu nhap so cong khac
echo.
set "CHOICE=1"
set /p CHOICE="> Chon [1, 2, hoac 3] (Nhan Enter de chon 1): "

set "PORT=8765"
if "%CHOICE%"=="2" set "PORT=5000"
if "%CHOICE%"=="3" (
    set /p PORT="> Nhap so cong ban muon chia se: "
)

echo.
echo ============================================================
echo Dang ket noi Cloudflare Tunnel toi cong %PORT% ...
echo.
echo Hay tim dong link co duoi: .trycloudflare.com
echo Vi du: https://xxxx-xxxx.trycloudflare.com
echo.
echo Copy link do gui cho moi nguoi de xem qua mang.
echo (De dung chia se: Tat cua so nay hoac bam Ctrl + C)
echo ============================================================
echo.

"%CF_EXE%" tunnel --url http://127.0.0.1:%PORT% --http-host-header 127.0.0.1

echo.
echo Ket noi da dung.
pause

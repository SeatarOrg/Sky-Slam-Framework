# Run from the project root with Windows PowerShell -STA after modules/desktop/build.cmd.
# -CheckTransport starts the real JSON service, without opening a capture session.
param(
    [switch]$CheckTransport,
    [ValidateSet('Debug','Release')][string]$Configuration = 'Release'
)
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationFramework,PresentationCore,WindowsBase,System.Web.Extensions
$root = Split-Path -Parent $PSScriptRoot
$outputPath = if ($Configuration -eq 'Debug') { 'bin/Debug' } else { 'dist' }
$exe = Get-Item -LiteralPath (Join-Path $root ("modules/desktop/$outputPath/" + [char]0x8ffd + [char]0x5149 + '.exe'))
$asm = [Reflection.Assembly]::LoadFrom($exe.FullName)
$debug = $Configuration -eq 'Debug'
if ($debug -and !(Test-Path -LiteralPath ([IO.Path]::ChangeExtension($exe.FullName, '.pdb')))) { throw 'Missing Debug symbols' }
$debugInfo = $asm.GetCustomAttributes([Diagnostics.DebuggableAttribute], $false) | Select-Object -First 1
if ([bool]$debugInfo.IsJITOptimizerDisabled -ne $debug) { throw "Unexpected optimization for $Configuration" }
[Windows.Application]::ResourceAssembly = $asm
$app = New-Object Windows.Application
$styleUri = [Uri]::new(('/' + $asm.GetName().Name + ';component/Themes/Styles.xaml'),[UriKind]::Relative)
$app.Resources = [Windows.Application]::LoadComponent($styleUri)
$app.add_DispatcherUnhandledException({ param($source,$eventArgs)
    [Console]::Error.WriteLine($eventArgs.Exception.ToString())
})
$app.ShutdownMode = 'OnExplicitShutdown'
$shell = [Activator]::CreateInstance($asm.GetType('Zhuiguang.Shell'))
if (!$shell.Icon -or !$app.Resources.Contains('Panel')) { throw 'Missing shell icon or styles' }
Write-Output "OK $Configuration shell resources and optimization"
$flags = [Reflection.BindingFlags]'Instance,NonPublic,Public'
$kind = $asm.GetType('Zhuiguang.Rendering.OverlayController')
$serializer = New-Object System.Web.Script.Serialization.JavaScriptSerializer
function Read-OverlayField($name) { $kind.GetField($name,$flags).GetValue($controller) }
function Invoke-OverlayMethod($name, [object[]]$values) { $kind.GetMethod($name,$flags).Invoke($controller,$values) }
function Test-PanelPixels($window, $name, $glass) {
    if (!$window.AllowsTransparency -or $window.Background.Color.A -ne 0) { throw "Opaque window $name" }
    $surface = $window.Content
    if (!$surface.CornerRadius.Equals($app.Resources['WindowCorners'])) { throw "Mismatched shell corners on $name" }
    $w = [int][Math]::Ceiling($surface.ActualWidth)
    $h = [int][Math]::Ceiling($surface.ActualHeight)
    $bitmap = [Windows.Media.Imaging.RenderTargetBitmap]::new($w,$h,96,96,[Windows.Media.PixelFormats]::Pbgra32)
    $bitmap.Render($surface)
    $pixels = New-Object 'byte[]' ($w*$h*4)
    $bitmap.CopyPixels($pixels,$w*4,0)
    foreach ($i in @(0,($w-1),($w*($h-1)),($w*$h-1))) {
        if ($pixels[$i*4+3] -ne 0) { throw "Filled corner on $name" }
    }
    $alpha = $pixels[($w*8+8)*4+3]
    if ($alpha -le 0 -or $alpha -gt 220) { throw "Expected translucent $name, got alpha $alpha" }
    if ($name -eq 'map') {
        # The standalone viewer keeps its dark canvas opaque even with a translucent frame.
        $empty = $solid = 0
        for ($row = 62; $row -lt $h-24; $row += 4) {
            for ($col = 24; $col -lt $w-24; $col += 4) {
                $i = ($row*$w+$col)*4
                if ($pixels[$i+3] -ne 255) { throw 'Translucent cloud canvas' }
                if ($pixels[$i] -eq 39 -and $pixels[$i+1] -eq 24 -and $pixels[$i+2] -eq 15) { $empty++ }
                else { $solid++ }
            }
        }
        if ($empty -lt 100 -or $solid -lt 100) { throw "Unexpected cloud background / points $empty / $solid" }
    }
    Write-Output "OK $name rounded transparent corners, background alpha=$alpha, acrylic=$glass"
}
function Pump-Desktop([int]$ms) {
    $end = [DateTime]::UtcNow.AddMilliseconds($ms)
    do {
        $app.Dispatcher.Invoke([Action]{},[Windows.Threading.DispatcherPriority]::ApplicationIdle)
        Start-Sleep -Milliseconds 10
    } while ([DateTime]::UtcNow -lt $end)
}
$target = New-Object Windows.Window
$target.ShowInTaskbar = $false
$target.ShowActivated = $false
$target.WindowStyle = 'None'
$target.Width = 1920
$target.Height = 1080
$target.Left = -18000
$target.Top = -18000
$target.Show()
$handle = [Windows.Interop.WindowInteropHelper]::new($target).Handle.ToInt64()
try {
    if ($CheckTransport) {
        $vm = $shell.DataContext
        $service = $vm.GetType().GetField('session',$flags).GetValue($vm)
        $serviceType = $service.GetType()
        function Push-TestEvent($json) {
            $message = $serializer.DeserializeObject($json)
            $serviceType.GetMethod('Receive',$flags).Invoke($service,@($message))
        }
        try {
            $homeView = $shell.FindName('Home')
            $homeView.FindName('Start').Command.Execute($null)
            for ($i=0; $i -lt 400 -and !$vm.Home.Connected; $i++) { Pump-Desktop 50 }
            if (!$serviceType.GetProperty('ClientRendering',$flags).GetValue($service)) { throw ('No v1.1 handshake ' + $vm.Home.Status) }
            if (!$homeView.FindName('MapTab').IsEnabled) { throw 'Ready state did not enable maps' }
            $controller = [Activator]::CreateInstance($kind,$flags,$null,@($false,'Test'),$null)
            $serviceType.GetField('overlays',$flags).SetValue($service,$controller)
            $serviceType.GetField('sessionId',$flags).SetValue($service,'demo')
            $serviceType.GetField('mapId',$flags).SetValue($service,$vm.Maps.Selected.Id)
            Push-TestEvent ('{"type":"event","session_id":"demo","event":"window.changed","data":{"window":{"hwnd":'+$handle+'}}}')
            Push-TestEvent '{"type":"event","session_id":"demo","event":"window.geometry_changed","data":{"x":-18000,"y":-18000,"width":1920,"height":1080,"dpi":96,"visible":true,"minimized":false}}'
            for ($i=0; $i -lt 200 -and !(Read-OverlayField loaded); $i++) { Pump-Desktop 50 }
            if (!(Read-OverlayField loaded)) { throw ('No map.resource ' + $vm.Home.Status) }
            if ($vm.History.Entries.Count -ne 0) { throw $vm.History.Entries[0].Description }
            Push-TestEvent '{"type":"event","session_id":"demo","event":"session.stopped","data":{"reason":"requested"}}'
            if ($serviceType.GetProperty('HasOverlay',$flags).GetValue($service)) { throw 'Stale overlay controller' }
            Write-Output 'OK WPF to tools.ui_api handshake, subscriptions and map.resource'
        } finally { $vm.Dispose() }
    }
    foreach ($glass in @($false,$true)) {
        $controller = [Activator]::CreateInstance($kind,$flags,$null,@($glass,'Test'),$null)
        Write-Output "Loading WPF, acrylic=$glass"
        try {
            Invoke-OverlayMethod Attach @($serializer.DeserializeObject('{"hwnd":'+$handle+'}'))
            Invoke-OverlayMethod Geometry @($serializer.DeserializeObject('{"x":-18000,"y":-18000,"width":1920,"height":1080,"dpi":96,"visible":true,"minimized":false}'))
            Invoke-OverlayMethod Configure @($true,$true,$true)
            Invoke-OverlayMethod LoadCloud @([IO.Path]::Combine($root,'map/yu_jing/fused.ply'))
            Invoke-OverlayMethod Status @('ready')
            Invoke-OverlayMethod Log @('smoke test')
            for ($i=0; $i -lt 100 -and !(Read-OverlayField loaded); $i++) { Pump-Desktop 50 }
            Pump-Desktop 100
            if (!(Read-OverlayField loaded)) { throw ('Cloud load failed or timed out ' + (Read-OverlayField lines).Text) }
            foreach ($name in @('map','boxes','console','status','count')) {
                $w = Read-OverlayField $name
                if (!$w.IsVisible -or $w.ActualWidth -lt 100) { throw "Bad surface $name $($w.ActualWidth)" }
                $hwnd = [Windows.Interop.WindowInteropHelper]::new($w).Handle
                $style = $w.GetType().GetMethod('GetWindowLong',[Reflection.BindingFlags]'NonPublic,Static').Invoke($null,@($hwnd,-20))
                if (($style -band 0x8000000) -eq 0 -or (($style -band 32) -eq 0) -ne ($name -eq 'map')) { throw "Bad input style $name $style" }
                if ($name -ne 'boxes') { Test-PanelPixels $w $name $glass }
            }
            $now = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
            Invoke-OverlayMethod Hloc @($serializer.DeserializeObject('{"captured_at_ms":'+$now+',"localized":true,"position":[0,0,0],"direction":[0,1,1],"distance":4.5,"points":123}'))
            Invoke-OverlayMethod Yolo @($serializer.DeserializeObject('{"captured_at_ms":'+$now+',"width":1280,"height":720,"detections":[{"label":"Player","score":0.95,"xyxy":[100,120,280,360]}]}'))
            Pump-Desktop 100
            if ((Read-OverlayField badge).Text -notmatch '1 ' -or (Read-OverlayField mapInfo).Text -notmatch '123') { throw 'Missing pose or labels' }
            foreach ($name in @('cloud','detections')) {
                $visual = Read-OverlayField $name
                $dpi = [Windows.Media.VisualTreeHelper]::GetDpi($visual)
                $bmp = [Windows.Media.Imaging.RenderTargetBitmap]::new(
                    [int]($visual.ActualWidth*$dpi.DpiScaleX),[int]($visual.ActualHeight*$dpi.DpiScaleY),
                    $dpi.PixelsPerInchX,$dpi.PixelsPerInchY,[Windows.Media.PixelFormats]::Pbgra32)
                $bmp.Render($visual)
                $pixels = New-Object 'int[]' ($bmp.PixelWidth*$bmp.PixelHeight)
                $bmp.CopyPixels($pixels,$bmp.PixelWidth*4,0)
                $changed = $false
                foreach ($pixel in $pixels) { if ($pixel -ne $pixels[0]) { $changed = $true; break } }
                if (!$changed) { throw "Blank $name" }
                if ($name -eq 'detections') {
                    $x = [int][Math]::Round(100*$bmp.PixelWidth/1280)
                    $y = [int][Math]::Round(120*$bmp.PixelHeight/720)
                    $corner = $pixels[$y*$bmp.PixelWidth+$x]
                    if (($corner -band 0xffffff) -ne 0x30f073) { throw 'Missing square green detection corner' }
                    if ($pixels[($y-10)*$bmp.PixelWidth+$x+2] -ne 0) { throw 'Unexpected filled label background' }
                    # Three raw boxes become one locked group beside a green player.
                    $now = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
                    $tracked = $serializer.DeserializeObject('{"captured_at_ms":'+$now+',"width":1280,"height":720,"detections":[{},{},{},{}],"overlay":[{"label":"player","score":0.95,"xyxy":[100,120,280,360]},{"label":"small_red_candle","score":0.88,"xyxy":[600,120,650,180],"locked":true}]}')
                    Invoke-OverlayMethod Yolo @($tracked)
                    if ((Read-OverlayField badge).Text -notmatch '2 ') { throw 'Expected two overlay boxes' }
                    $candleX = [int][Math]::Round(600*$bmp.PixelWidth/1280)
                    foreach ($expected in @(0xff9800,0x30f073)) {
                        Pump-Desktop 30
                        $bmp.Clear()
                        $bmp.Render($visual)
                        $bmp.CopyPixels($pixels,$bmp.PixelWidth*4,0)
                        if (($pixels[$y*$bmp.PixelWidth+$candleX] -band 0xffffff) -ne $expected) { throw "Wrong candle colour, expected $expected" }
                        if (($pixels[$y*$bmp.PixelWidth+$x] -band 0xffffff) -ne 0x30f073) { throw 'Player was highlighted' }
                        if ($expected -eq 0xff9800) { Pump-Desktop 370 }
                    }
                    Write-Output 'OK grouped count, orange lock, green player and lock expiry'
                }
            }
            # A 1080p client at 200% scaling has only 540 logical pixels of height.
            Invoke-OverlayMethod Geometry @($serializer.DeserializeObject('{"x":-18000,"y":-18000,"width":1920,"height":1080,"dpi":192,"visible":true,"minimized":false}'))
            Pump-Desktop 100
            $mapPanel = Read-OverlayField map
            $mapEnd = $mapPanel.PointToScreen([Windows.Point]::new($mapPanel.ActualWidth,$mapPanel.ActualHeight))
            $logStart = (Read-OverlayField console).PointToScreen([Windows.Point]::new(0,0))
            $statusStart = (Read-OverlayField status).PointToScreen([Windows.Point]::new(0,0))
            if ($mapEnd.Y -ge $logStart.Y -or $mapEnd.X -ge $statusStart.X) { throw 'Overlapping default panels at 200% DPI' }
            Invoke-OverlayMethod Configure @($false,$false,$false)
            Invoke-OverlayMethod SetView @('yolo')
            if ((Read-OverlayField map).IsVisible -or (Read-OverlayField status).IsVisible -or !(Read-OverlayField boxes).IsVisible) { throw 'Invalid view switch' }
            Invoke-OverlayMethod Geometry @($serializer.DeserializeObject('{"x":-17960,"y":-18000,"width":1920,"height":1080,"dpi":96,"visible":false,"minimized":true}'))
            if ((Read-OverlayField boxes).IsVisible) { throw 'Minimized target still showing boxes' }
            Invoke-OverlayMethod Geometry @($serializer.DeserializeObject('{"x":-17960,"y":-18000,"width":1920,"height":1080,"dpi":96,"visible":true,"minimized":false}'))
            if (!(Read-OverlayField boxes).IsVisible) { throw 'Target did not restore' }
            Pump-Desktop 1100
            if ((Read-OverlayField boxesUntil) -or (Read-OverlayField poseUntil)) { throw 'Stale frame' }
            Write-Output "OK overlay, acrylic=$glass"
        } finally { $controller.Dispose() }
    }
} catch {
    [Console]::Error.WriteLine($_.Exception.ToString() + $_.ScriptStackTrace)
    throw
} finally { $target.Close(); $app.Shutdown() }

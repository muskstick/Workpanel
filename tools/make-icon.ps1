# Draws the Workpanel icon (a white rounded "W" on a violet-blue-cyan rounded square) with WPF and writes
# Assets\Workpanel.ico with every size Windows asks for. Small sizes (32 px and below) are drawn without the
# shadow and with a slightly thicker W, so they stay crisp. 256 px is stored as PNG, the rest as 32-bit bitmaps.
# Keep this file ASCII only.
#
#   powershell -STA -ExecutionPolicy Bypass -File tools\make-icon.ps1 [-Out Assets\Workpanel.ico] [-Preview sheet.png]
param(
  [string]$Out = '',
  [string]$Preview = ''
)
$ErrorActionPreference = 'Stop'
if (-not $Out) { $Out = Join-Path (Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)) 'Assets\Workpanel.ico' }
Add-Type -AssemblyName PresentationFramework, PresentationCore, WindowsBase

function IconXaml([int]$size) {
  $small = $size -le 32
  $thickness = if ($small) { 34 } else { 30 }
  $effect = if ($small) { '' } else {
    '<Polyline.Effect><DropShadowEffect BlurRadius="16" ShadowDepth="5" Direction="270" Opacity="0.3" Color="#101850"/></Polyline.Effect>' }
  @"
<Canvas xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation" Width="256" Height="256">
  <Rectangle Canvas.Left="8" Canvas.Top="8" Width="240" Height="240" RadiusX="56" RadiusY="56">
    <Rectangle.Fill>
      <LinearGradientBrush StartPoint="0,0" EndPoint="1,1">
        <GradientStop Color="#7B61FF" Offset="0"/>
        <GradientStop Color="#3D6BF2" Offset="0.55"/>
        <GradientStop Color="#1FB6E8" Offset="1"/>
      </LinearGradientBrush>
    </Rectangle.Fill>
  </Rectangle>
  <Polyline Points="58,84 93,178 128,112 163,178 198,84" Stroke="White" StrokeThickness="$thickness"
            StrokeLineJoin="Round" StrokeStartLineCap="Round" StrokeEndLineCap="Round">$effect</Polyline>
</Canvas>
"@
}

# straight (not premultiplied) BGRA pixels of the icon drawn at one size
function Render([int]$size) {
  $canvas = [Windows.Markup.XamlReader]::Parse((IconXaml $size))
  $box = New-Object Windows.Controls.Viewbox
  $box.Width = $size; $box.Height = $size; $box.Child = $canvas
  $box.Measure([Windows.Size]::new($size, $size))
  $box.Arrange([Windows.Rect]::new(0, 0, $size, $size))
  $box.UpdateLayout()
  $bmp = [Windows.Media.Imaging.RenderTargetBitmap]::new($size, $size, 96, 96, [Windows.Media.PixelFormats]::Pbgra32)
  $bmp.Render($box)
  $straight = [Windows.Media.Imaging.FormatConvertedBitmap]::new($bmp, [Windows.Media.PixelFormats]::Bgra32, $null, 0)
  $straight.Freeze()
  $straight
}

function PngBytes($bitmap) {
  $enc = New-Object Windows.Media.Imaging.PngBitmapEncoder
  $enc.Frames.Add([Windows.Media.Imaging.BitmapFrame]::Create($bitmap))
  $ms = New-Object IO.MemoryStream
  $enc.Save($ms)
  $ms.ToArray()
}

# an icon frame as a 32-bit DIB: header, bottom-up BGRA rows, then the 1-bit AND mask (1 = transparent)
function DibBytes($bitmap, [int]$size) {
  $stride = $size * 4
  $pixels = New-Object byte[] ($stride * $size)
  $bitmap.CopyPixels($pixels, $stride, 0)
  $maskStride = [int]([Math]::Ceiling($size / 32.0) * 4)
  $ms = New-Object IO.MemoryStream
  $w = New-Object IO.BinaryWriter($ms)
  $w.Write([uint32]40); $w.Write([int32]$size); $w.Write([int32]($size * 2))
  $w.Write([uint16]1); $w.Write([uint16]32); $w.Write([uint32]0)
  $w.Write([uint32]($stride * $size + $maskStride * $size))
  $w.Write([int32]0); $w.Write([int32]0); $w.Write([uint32]0); $w.Write([uint32]0)
  for ($y = $size - 1; $y -ge 0; $y--) { $w.Write($pixels, $y * $stride, $stride) }
  for ($y = $size - 1; $y -ge 0; $y--) {
    $row = New-Object byte[] $maskStride
    for ($x = 0; $x -lt $size; $x++) {
      if ($pixels[$y * $stride + $x * 4 + 3] -eq 0) { $row[[int][Math]::Floor($x / 8)] = $row[[int][Math]::Floor($x / 8)] -bor (0x80 -shr ($x % 8)) }
    }
    $w.Write($row)
  }
  $w.Flush()
  $ms.ToArray()
}

$sizes = 16, 20, 24, 32, 40, 48, 64, 128, 256
$frames = foreach ($s in $sizes) {
  $bmp = Render $s
  [pscustomobject]@{ Size = $s; Bitmap = $bmp; Data = $(if ($s -ge 256) { PngBytes $bmp } else { DibBytes $bmp $s }) }
}

New-Item -ItemType Directory -Force (Split-Path -Parent $Out) | Out-Null
$ms = New-Object IO.MemoryStream
$w = New-Object IO.BinaryWriter($ms)
$w.Write([uint16]0); $w.Write([uint16]1); $w.Write([uint16]$frames.Count)
$offset = 6 + 16 * $frames.Count
foreach ($f in $frames) {
  $dim = if ($f.Size -ge 256) { 0 } else { $f.Size }
  $w.Write([byte]$dim); $w.Write([byte]$dim); $w.Write([byte]0); $w.Write([byte]0)
  $w.Write([uint16]1); $w.Write([uint16]32); $w.Write([uint32]$f.Data.Length); $w.Write([uint32]$offset)
  $offset += $f.Data.Length
}
foreach ($f in $frames) { $w.Write([byte[]]$f.Data) }
$w.Flush()
[IO.File]::WriteAllBytes($Out, $ms.ToArray())
"wrote $Out ($($ms.Length) bytes, sizes $($sizes -join ', '))"

# optional preview: every size at its real size, and the small ones blown up 8x (nearest neighbour)
if ($Preview) {
  $visual = New-Object Windows.Media.DrawingVisual
  $dc = $visual.RenderOpen()
  $dc.DrawRectangle([Windows.Media.Brushes]::White, $null, [Windows.Rect]::new(0, 0, 1100, 560))
  $x = 16
  foreach ($f in $frames) { $dc.DrawImage($f.Bitmap, [Windows.Rect]::new($x, 16 + 256 - $f.Size, $f.Size, $f.Size)); $x += $f.Size + 16 }
  $x = 16
  foreach ($f in $frames | Where-Object { $_.Size -le 32 }) {
    $group = New-Object Windows.Media.DrawingGroup
    [Windows.Media.RenderOptions]::SetBitmapScalingMode($group, [Windows.Media.BitmapScalingMode]::NearestNeighbor)
    $inner = $group.Open(); $inner.DrawImage($f.Bitmap, [Windows.Rect]::new($x, 290, $f.Size * 8, $f.Size * 8)); $inner.Close()
    $dc.DrawDrawing($group)
    $x += $f.Size * 8 + 16
  }
  $dc.Close()
  $sheet = [Windows.Media.Imaging.RenderTargetBitmap]::new(1100, 560, 96, 96, [Windows.Media.PixelFormats]::Pbgra32)
  $sheet.Render($visual)
  [IO.File]::WriteAllBytes($Preview, (PngBytes $sheet))
  "preview $Preview"
}

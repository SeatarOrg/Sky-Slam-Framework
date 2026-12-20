using System;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Interop;
using System.Windows.Media;

namespace Zhuiguang.Rendering
{
    // Keep our windows immediately above the game, below unrelated covering windows.
    // Only desktop-owned HWNDs are moved or styled. All positions are physical pixels.
    internal sealed class GameLayer : Window
    {
        private const int ExStyle = -20, Transparent = 0x20, ToolWindow = 0x80, NoActivate = 0x08000000;
        private const int ExTopmost = 8, NoZOrder = 4, NoFocus = 16, NoOwnerZOrder = 512;
        private static readonly IntPtr Promote = new IntPtr(-1), Demote = new IntPtr(-2);
        private readonly bool interactive;
        private IntPtr handle;
        private bool disposing;
        internal IntPtr Handle => handle;

        [StructLayout(LayoutKind.Sequential)]
        private struct Bounds { public int Left, Top, Right, Bottom; }
        [DllImport("user32.dll")] private static extern int GetWindowLong(IntPtr w, int key);
        [DllImport("user32.dll")] private static extern int SetWindowLong(IntPtr w, int key, int value);
        [DllImport("user32.dll")] private static extern IntPtr GetWindow(IntPtr w, int command);
        [DllImport("user32.dll")] private static extern bool GetWindowRect(IntPtr w, out Bounds rect);
        [DllImport("user32.dll")] internal static extern bool IsWindowVisible(IntPtr w);
        [DllImport("user32.dll")] internal static extern bool IsIconic(IntPtr w);
        [DllImport("user32.dll")] internal static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] private static extern bool SetWindowPos(IntPtr w, IntPtr above, int x, int y, int width, int height, int flags);

        internal GameLayer(string title, FrameworkElement surface, bool interactive = false)
        {
            this.interactive = interactive;
            Title = "追光 · " + title;
            ShowInTaskbar = false;
            ShowActivated = false;
            WindowStyle = WindowStyle.None;
            ResizeMode = ResizeMode.NoResize;
            // WPF supplies all panel pixels, including the transparent corners. A native
            // backdrop would also fill the empty parts of this layered window.
            AllowsTransparency = true;
            Background = Brushes.Transparent;
            FontFamily = new FontFamily("Microsoft YaHei UI");
            Foreground = (Brush)FindResource("Ink");
            Content = surface;
            Width = Height = 1;
            Left = Top = -32000;
        }

        protected override void OnSourceInitialized(EventArgs e)
        {
            base.OnSourceInitialized(e);
            handle = new WindowInteropHelper(this).Handle;
            int style = GetWindowLong(handle, ExStyle) | ToolWindow | NoActivate;
            SetWindowLong(handle, ExStyle, interactive ? style & ~Transparent : style | Transparent);
        }

        internal void Release()
        {
            disposing = true;
            Close();
        }

        protected override void OnClosing(System.ComponentModel.CancelEventArgs e)
        {
            if (!disposing && !Dispatcher.HasShutdownStarted) e.Cancel = true;
            base.OnClosing(e);
        }

        private static bool Pinned(IntPtr w) => (GetWindowLong(w, ExStyle) & ExTopmost) != 0;
        private static IntPtr Above(IntPtr w)
        {
            for (int i = 0; i < 1024; i++)
            {
                w = GetWindow(w,3); // GW_HWNDPREV
                if (w == IntPtr.Zero || IsWindowVisible(w)) break;
            }
            return w;
        }

        internal void Place(IntPtr below, bool foreground, int x, int y, int w, int h)
        {
            if (!IsVisible) Show();
            bool pinned = foreground || Pinned(below);
            int flags = NoFocus | NoOwnerZOrder;
            if (Pinned(handle) != pinned)
                SetWindowPos(handle,pinned ? Promote : Demote,x,y,w,h,flags);
            var above = Above(below);
            if (above == handle)
            {
                Bounds r;
                if (GetWindowRect(handle,out r) && r.Left == x && r.Top == y && r.Right == x+w && r.Bottom == y+h) return;
                flags |= NoZOrder;
            }
            else if (foreground && (above == IntPtr.Zero || !Pinned(above))) above = Promote;
            else if (!pinned && above != IntPtr.Zero && Pinned(above)) above = IntPtr.Zero;
            SetWindowPos(handle,above,x,y,w,h,flags);
        }
    }
}

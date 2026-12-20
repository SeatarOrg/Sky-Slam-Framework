using System;
using System.Runtime.InteropServices;

namespace Zhuiguang.Interop
{
    internal static class WindowEffects
    {
        [StructLayout(LayoutKind.Sequential)]
        private struct AccentPolicy
        {
            public int State, Flags;
            public uint GradientColor;
            public int AnimationId;
        }

        [StructLayout(LayoutKind.Sequential)]
        private struct CompositionAttribute
        {
            public int Attribute;
            public IntPtr Data;
            public UIntPtr Size;
        }

        [DllImport("user32.dll")]
        private static extern bool SetWindowCompositionAttribute(IntPtr hwnd, ref CompositionAttribute attribute);

        [DllImport("dwmapi.dll")]
        private static extern int DwmSetWindowAttribute(IntPtr hwnd, int attribute, ref int value, int size);

        internal static bool SetAcrylic(IntPtr hwnd, bool enabled)
        {
            const int WCA_ACCENT_POLICY = 19, ACCENT_ENABLE_ACRYLICBLURBEHIND = 4;
            var policy = new AccentPolicy
            {
                State = enabled ? ACCENT_ENABLE_ACRYLICBLURBEHIND : 0,
                GradientColor = enabled ? 0xBEFFFAF5u : 0u // AABBGGRR, shared with tools/acrylic.py.
            };
            int size = Marshal.SizeOf(policy);
            var attribute = new CompositionAttribute
            {
                Attribute = WCA_ACCENT_POLICY,
                Size = (UIntPtr)size,
                Data = Marshal.AllocHGlobal(size)
            };
            try
            {
                Marshal.StructureToPtr(policy, attribute.Data, false);
                return SetWindowCompositionAttribute(hwnd, ref attribute);
            }
            catch (EntryPointNotFoundException)
            {
                return false;
            }
            finally
            {
                Marshal.FreeHGlobal(attribute.Data);
            }
        }

        internal static void RoundCorners(IntPtr hwnd)
        {
            // WindowChrome alone leaves the system acrylic square. Ask DWM to clip the whole surface.
            const int DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2;
            int preference = DWMWCP_ROUND;
            DwmSetWindowAttribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE, ref preference, sizeof(int));
        }
    }
}

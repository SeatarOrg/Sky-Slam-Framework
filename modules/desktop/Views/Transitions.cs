using System;
using System.Windows.Media.Animation;

namespace Zhuiguang
{
    internal static class Transitions
    {
        internal static DoubleAnimation Create(double from, double to, int ms)
        {
            return new DoubleAnimation(from, to, TimeSpan.FromMilliseconds(ms))
            {
                EasingFunction = new CubicEase { EasingMode = EasingMode.EaseOut },
                FillBehavior = FillBehavior.Stop
            };
        }
    }
}

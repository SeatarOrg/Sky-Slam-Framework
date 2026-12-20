using System;
using System.Collections;
using System.Globalization;
using System.Windows;
using System.Windows.Media;
using Json = System.Collections.Generic.Dictionary<string, object>;

namespace Zhuiguang.Rendering
{
    internal sealed class DetectionView : FrameworkElement
    {
        private Json frame;
        private IList items;
        private Json locked;
        private static readonly Typeface Face = new Typeface(new FontFamily("Microsoft YaHei UI"),
            FontStyles.Normal, FontWeights.SemiBold, FontStretches.Normal);
        private static readonly Brush Green = new SolidColorBrush(Color.FromRgb(48,240,115));
        private static readonly Brush Orange = new SolidColorBrush(Color.FromRgb(255,152,0));
        private readonly Brush ink = (Brush)Application.Current.FindResource("Ink");

        internal int Update(Json data, bool fresh)
        {
            frame = data;
            items = data == null ? null : (IList)(data.TryGetValue("overlay", out var overlay)
                ? overlay : data["detections"]);
            locked = null;
            if (fresh && items != null)
                foreach (Json item in items)
                    if (item.TryGetValue("locked", out var value) && true.Equals(value))
                    {
                        locked = item;
                        break;
                    }
            InvalidateVisual();
            return items?.Count ?? 0;
        }

        internal void ClearLock()
        {
            if (locked == null) return;
            locked = null;
            InvalidateVisual();
        }

        protected override void OnRender(DrawingContext dc)
        {
            if (frame == null) return;
            double sx = ActualWidth / Convert.ToDouble(frame["width"]);
            double sy = ActualHeight / Convert.ToDouble(frame["height"]);
            double dpi = VisualTreeHelper.GetDpi(this).PixelsPerDip;
            double pixel = 1 / dpi;
            double Snap(double value) => Math.Round(value * dpi) / dpi;
            var outline = new Pen(Green, 2 * pixel) { LineJoin = PenLineJoin.Miter };
            var highlight = new Pen(Orange, 2 * pixel) { LineJoin = PenLineJoin.Miter };
            foreach (Json item in items)
            {
                var xy = (IList)item["xyxy"];
                var rect = new Rect(new Point(Snap(Convert.ToDouble(xy[0])*sx),Snap(Convert.ToDouble(xy[1])*sy)),
                                    new Point(Snap(Convert.ToDouble(xy[2])*sx),Snap(Convert.ToDouble(xy[3])*sy)));
                dc.DrawRectangle(null,item == locked ? highlight : outline,rect);
                var title = string.Format(CultureInfo.InvariantCulture,"{0}  {1:F2}",item["label"],item["score"]);
                var text = new FormattedText(title,CultureInfo.CurrentUICulture,FlowDirection.LeftToRight,
                    Face,14,ink,dpi);
                double left = Snap(Math.Max(pixel, Math.Min(rect.Left + 4, ActualWidth - text.Width - pixel)));
                double top = Snap((rect.Top >= 22 ? rect.Top - 22 : rect.Top + 2) + (21 - text.Height) / 2);
                // Keep the game visible between glyphs, with a one-device-pixel outline.
                dc.DrawText(text,new Point(left-pixel,top));
                dc.DrawText(text,new Point(left+pixel,top));
                dc.DrawText(text,new Point(left,top-pixel));
                dc.DrawText(text,new Point(left,top+pixel));
                text.SetForegroundBrush(Brushes.White);
                dc.DrawText(text,new Point(left,top));
            }
        }
    }
}

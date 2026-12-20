using System;
using System.Collections;
using System.Windows;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Media.Media3D;
using Json = System.Collections.Generic.Dictionary<string, object>;

namespace Zhuiguang.Rendering
{
    internal sealed class CloudView : FrameworkElement
    {
        private PointCloud cloud;
        private Vector3D right, down, eye, position, direction;
        private Point drag;
        private double zoom, scale;
        private bool located, dirty;
        private WriteableBitmap image;
        private int[] pixels;
        private double[] depth;
        private static readonly Brush Cyan = new SolidColorBrush(Color.FromRgb(66,230,255));
        private static readonly Brush Background = new SolidColorBrush(Color.FromRgb(15,24,39));

        public CloudView()
        {
            ClipToBounds = true;
            ToolTip = "拖动旋转 · 滚轮缩放 · 双击复位";
            Reset();
            SizeChanged += (s,e) => {
                var radius = ((CornerRadius)FindResource("WindowCorners")).TopLeft;
                Clip = new RectangleGeometry(new Rect(RenderSize), radius, radius);
                dirty = true;
                InvalidateVisual();
            };
            MouseLeftButtonDown += (s,e) => {
                if (e.ClickCount == 2) { Reset(); return; }
                drag = e.GetPosition(this);
                CaptureMouse();
            };
            MouseLeftButtonUp += (s,e) => ReleaseMouseCapture();
            MouseMove += Rotate;
            MouseWheel += (s,e) => {
                zoom = Math.Max(.6, Math.Min(5, zoom * Math.Pow(1.15, e.Delta / 120.0)));
                dirty = true;
                InvalidateVisual();
            };
        }

        internal void SetCloud(PointCloud points) { cloud = points; Reset(); }

        private void Reset()
        {
            right = new Vector3D(-1,0,0); down = new Vector3D(0,0,1); eye = new Vector3D(0,-1,0);
            zoom = 1;
            dirty = true;
            InvalidateVisual();
        }

        private void Rotate(object sender, MouseEventArgs e)
        {
            if (!IsMouseCaptured) return;
            var next = e.GetPosition(this);
            var delta = next - drag;
            drag = next;
            if (delta.Length < .01) return;
            var rot = Matrix3D.Identity;
            rot.Rotate(new Quaternion(-delta.Y * right + delta.X * down, delta.Length * .45));
            right = rot.Transform(right); down = rot.Transform(down); eye = rot.Transform(eye);
            dirty = true;
            InvalidateVisual();
        }

        private static Vector3D VectorOf(IList values) => values == null ? new Vector3D() :
            new Vector3D(Convert.ToDouble(values[0]), Convert.ToDouble(values[1]), Convert.ToDouble(values[2]));

        internal void Locate(Json data)
        {
            located = data != null && (bool)data["localized"];
            if (located)
            {
                position = VectorOf((IList)data["position"]);
                direction = VectorOf((IList)data["direction"]);
            }
            InvalidateVisual();
        }

        // Match the standalone cross dilation: a real point always owns its center pixel.
        private void Expand(int i, int w, int h)
        {
            if (!double.IsNegativeInfinity(depth[i])) return;
            int nearest = i;
            if (i % w > 0 && depth[i-1] > depth[nearest]) nearest = i-1;
            if (i % w < w-1 && depth[i+1] > depth[nearest]) nearest = i+1;
            if (i >= w && depth[i-w] > depth[nearest]) nearest = i-w;
            if (i < w*(h-1) && depth[i+w] > depth[nearest]) nearest = i+w;
            pixels[i] = pixels[nearest];
        }

        // Rebuild only on a view change. Depth testing avoids sorting every point while dragging.
        private void Rasterize(int w, int h)
        {
            if (image == null || w != image.PixelWidth || h != image.PixelHeight)
            {
                image = new WriteableBitmap(w,h,96,96,PixelFormats.Pbgra32,null);
                depth = new double[w*h]; pixels = new int[w*h];
            }
            for (int i = 0; i < depth.Length; i++) { depth[i] = double.NegativeInfinity; pixels[i] = 0; }
            scale = Math.Min(w,h) * 1.2 * zoom / cloud.Radius;
            foreach (var pt in cloud.Points)
            {
                var p = pt.Position - cloud.Center;
                int x = (int)(w * .5 + Vector3D.DotProduct(p,right)*scale);
                int y = (int)(h * .5 + Vector3D.DotProduct(p,down)*scale);
                if (x < 0 || x >= w || y < 0 || y >= h) continue;
                int i = y*w + x;
                double z = Vector3D.DotProduct(p,eye);
                if (z <= depth[i]) continue;
                depth[i] = z;
                pixels[i] = pt.Color | unchecked((int)0xFF000000);
            }
            for (int i = 0; i < pixels.Length; i++) Expand(i,w,h);
            image.WritePixels(new Int32Rect(0,0,w,h), pixels, w*4, 0);
            dirty = false;
        }

        private static void DrawArrow(DrawingContext dc, Point start, Vector axis, Brush brush,
                                      double thickness, double notch, double length, double wing)
        {
            var tip = start + axis * 35;
            var normal = new Vector(-axis.Y,axis.X) * (wing + thickness / 2);
            var head = new StreamGeometry();
            using (var path = head.Open())
            {
                path.BeginFigure(tip,true,true);
                path.LineTo(tip - axis * length + normal,true,false);
                path.LineTo(tip - axis * notch,true,false);
                path.LineTo(tip - axis * length - normal,true,false);
            }
            dc.DrawLine(new Pen(brush, thickness),start,tip - axis * (notch / 2));
            dc.DrawGeometry(brush,null,head);
        }

        protected override void OnRender(DrawingContext dc)
        {
            var area = new Rect(RenderSize);
            dc.DrawRectangle(Background,null,area);
            if (cloud == null) return;
            int w = (int)ActualWidth, h = (int)ActualHeight;
            if (w < 4 || h < 4) return;
            if (dirty) Rasterize(w,h);
            dc.DrawImage(image,area);
            if (!located) return;
            var p = position - cloud.Center;
            var origin = new Point(w*.5 + Vector3D.DotProduct(p,right)*scale, h*.5 + Vector3D.DotProduct(p,down)*scale);
            var arrow = new Vector(Vector3D.DotProduct(direction,right),Vector3D.DotProduct(direction,down));
            if (arrow.Length > .05)
            {
                arrow.Normalize();
                DrawArrow(dc,origin,arrow,Brushes.Black,7,13,15,7);
                DrawArrow(dc,origin,arrow,Cyan,3,8,10,3);
            }
            dc.DrawEllipse(Cyan,new Pen(Brushes.Black,3),origin,6,6);
        }
    }
}

using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using System.Threading;
using System.Windows.Media.Media3D;

namespace Zhuiguang.Rendering
{
    // A bounded sample of a local PLY. No model, Python environment or network access required.
    internal sealed class PointCloud
    {
        internal struct Vertex { public Vector3D Position; public int Color; }
        internal readonly Vertex[] Points;
        internal readonly Vector3D Center;
        internal readonly double Radius;

        private PointCloud(List<Vertex> points)
        {
            if (points.Count == 0) throw new InvalidDataException("点云没有有效坐标");
            Points = points.ToArray();
            var low = new double[3];
            var high = new double[3];
            var axis = new double[Points.Length];
            for (int a = 0; a < 3; a++)
            {
                for (int i = 0; i < Points.Length; i++)
                {
                    var v = Points[i].Position;
                    axis[i] = a == 0 ? v.X : a == 1 ? v.Y : v.Z;
                }
                Array.Sort(axis);
                low[a] = axis[axis.Length / 50];
                high[a] = axis[axis.Length - 1 - axis.Length / 50];
            }
            var lo = new Vector3D(low[0], low[1], low[2]);
            var hi = new Vector3D(high[0], high[1], high[2]);
            Center = (lo + hi) / 2;
            Radius = (hi - lo).Length;
            if (Radius <= 0) Radius = 1;
        }

        private static string[] Fields(Stream stream)
        {
            var line = new StringBuilder();
            int b;
            while ((b = stream.ReadByte()) >= 0 && b != 10)
            {
                if (line.Length >= 65536) throw new InvalidDataException("PLY 行过长");
                line.Append((char)b);
            }
            if (b < 0 && line.Length == 0) throw new EndOfStreamException();
            return line.ToString().Split((char[])null, StringSplitOptions.RemoveEmptyEntries);
        }

        private static readonly Dictionary<string, int> Sizes = new Dictionary<string, int> {
            {"char",1}, {"int8",1}, {"uchar",1}, {"uint8",1}, {"short",2}, {"int16",2},
            {"ushort",2}, {"uint16",2}, {"int",4}, {"int32",4}, {"uint",4}, {"uint32",4},
            {"float",4}, {"float32",4}, {"double",8}, {"float64",8} };

        private static double Scalar(byte[] row, int i, string type, bool reverse)
        {
            if (reverse) Array.Reverse(row, i, Sizes[type]);
            switch (type)
            {
                case "char": case "int8": return (sbyte)row[i];
                case "uchar": case "uint8": return row[i];
                case "short": case "int16": return BitConverter.ToInt16(row,i);
                case "ushort": case "uint16": return BitConverter.ToUInt16(row,i);
                case "int": case "int32": return BitConverter.ToInt32(row,i);
                case "uint": case "uint32": return BitConverter.ToUInt32(row,i);
                case "float": case "float32": return BitConverter.ToSingle(row,i);
                default: return BitConverter.ToDouble(row,i);
            }
        }

        private static int Channel(double v) => double.IsNaN(v) ? 0 : (int)Math.Max(0, Math.Min(255, v));

        internal static PointCloud Load(string path, CancellationToken cancel)
        {
            using (var stream = File.OpenRead(path))
            {
                if (Fields(stream)[0] != "ply") throw new InvalidDataException("地图不是 PLY 点云");
                var names = new List<string>();
                var offsets = new List<int>();
                var types = new List<string>();
                string format = null;
                int count = 0, stride = 0;
                bool vertices = false;
                while (true)
                {
                    cancel.ThrowIfCancellationRequested();
                    var f = Fields(stream);
                    if (f.Length == 0) continue;
                    if (f[0] == "end_header") break;
                    if (f[0] == "format") format = f[1];
                    if (f[0] == "element")
                    {
                        vertices = f[1] == "vertex";
                        if (vertices) count = int.Parse(f[2], CultureInfo.InvariantCulture);
                        else if (count == 0 && f[2] != "0") throw new InvalidDataException("请将顶点数据放在首位");
                    }
                    if (vertices && f[0] == "property")
                    {
                        if (!Sizes.ContainsKey(f[1]) || names.Count >= 1024) throw new InvalidDataException("不支持的顶点属性");
                        offsets.Add(stride); types.Add(f[1]); names.Add(f[2]); stride += Sizes[f[1]];
                    }
                }
                var ascii = format == "ascii";
                if (!ascii && format != "binary_little_endian" && format != "binary_big_endian")
                    throw new InvalidDataException("未知 PLY 格式");
                var reverse = (format == "binary_little_endian") != BitConverter.IsLittleEndian;
                var keys = new[] {"x","y","z","red","green","blue"};
                if (!names.Contains("red")) keys = new[] {"x","y","z","r","g","b"};
                int[] index = Array.ConvertAll(keys, k => names.IndexOf(k));
                if (count < 1 || index[0] < 0 || index[1] < 0 || index[2] < 0)
                    throw new InvalidDataException("缺少顶点坐标");
                if (!ascii && stream.Length - stream.Position < (long)count * stride) throw new EndOfStreamException();
                bool rgb = Array.IndexOf(index, -1) < 0;
                bool fractional = rgb && (types[index[3]].StartsWith("float") || types[index[3]] == "double");
                var row = new byte[stride];
                var v = new double[6];
                int size = Math.Min(count, 95000);
                var points = new List<Vertex>(size);
                var rng = new Random(0);
                // Pick one point from each interval. Read binary vertices in contiguous blocks.
                int blockSize = Math.Max(1, 65536 / stride);
                var block = new byte[blockSize * stride];
                int sample = 0, start = 0, interval = 0;
                for (int n = 0; n < count; n++)
                {
                    if ((n & 1023) == 0) cancel.ThrowIfCancellationRequested();
                    if (n == start)
                    {
                        interval++;
                        start = (int)((long)interval * count / size);
                        sample = rng.Next(n, start);
                    }
                    var fields = ascii ? Fields(stream) : null;
                    if (!ascii && n % blockSize == 0)
                    {
                        int length = Math.Min(count - n, blockSize) * stride;
                        for (int done = 0; done < length;)
                        {
                            int read = stream.Read(block, done, length - done);
                            if (read == 0) throw new EndOfStreamException();
                            done += read;
                        }
                    }
                    if (n != sample) continue;
                    if (!ascii) Buffer.BlockCopy(block, n % blockSize * stride, row, 0, stride);
                    for (int a = 0; a < (rgb ? 6 : 3); a++)
                    {
                        int k = index[a];
                        v[a] = ascii ? double.Parse(fields[k], CultureInfo.InvariantCulture) : Scalar(row, offsets[k], types[k], reverse);
                    }
                    var p = new Vector3D(v[0], v[1], v[2]);
                    if (double.IsInfinity(p.LengthSquared) || double.IsNaN(p.LengthSquared)) continue;
                    if (!rgb) v[3] = v[4] = v[5] = 180;
                    double gain = fractional && Math.Max(v[3], Math.Max(v[4], v[5])) <= 1 ? 255 : 1;
                    double dark = 1 - (.299*v[3] + .587*v[4] + .114*v[5]) * gain / 255;
                    double lift = 102 * dark * dark;
                    int color = Channel(v[3]*gain+lift) << 16 | Channel(v[4]*gain+lift) << 8 | Channel(v[5]*gain+lift);
                    points.Add(new Vertex { Position = p, Color = color });
                }
                return new PointCloud(points);
            }
        }
    }
}

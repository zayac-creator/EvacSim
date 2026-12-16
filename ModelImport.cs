using System.Globalization;
using System.IO;
using System.Windows;
using System.Windows.Media.Media3D;

namespace EvacPlan;

public record ModelVertex(double X, double Y, double Z)
{
    public bool IsValid() => ValidCoordinate(X) && ValidCoordinate(Y) && ValidCoordinate(Z);
    private static bool ValidCoordinate(double value) => double.IsFinite(value) && Math.Abs(value) <= 100_000;
}

public record ImportedModel(string Name, int Floor, ModelVertex[] Vertices, int[] Lines, int[] Triangles)
{
    public byte[]? ImagePng { get; init; }
    public bool PlanOnly { get; init; }
    private static readonly System.Runtime.CompilerServices.ConditionalWeakTable<ImportedModel, BoundsBox> bounds = new();
    private sealed record BoundsBox(Rect Value);
    public Rect Bounds => bounds.GetValue(this, item => new BoundsBox(new Rect(
        new Point(item.Vertices.Min(v => v.X), item.Vertices.Min(v => v.Z)),
        new Point(item.Vertices.Max(v => v.X), item.Vertices.Max(v => v.Z))))).Value;
    public bool IsValid(int floorCount) =>
        !string.IsNullOrWhiteSpace(Name) && Floor >= 0 && Floor < floorCount
        && Vertices is { Length: > 0 and <= ModelImport.VertexLimit }
        && Vertices.All(v => v is not null && v.IsValid())
        && Lines is { Length: <= ModelImport.VertexLimit * 2 } && Lines.Length % 2 == 0
        && Triangles is { Length: <= ModelImport.VertexLimit } && Triangles.Length % 3 == 0
        && (Lines.Length + Triangles.Length > 0 || ImagePng is { Length: > 8 and <= 16_777_216 } && Vertices.Length == 4)
        && Lines.Concat(Triangles).All(i => i >= 0 && i < Vertices.Length);
}

internal static class ModelImport
{
    internal const int VertexLimit = 300_000;

    public static ImportedModel Read(string path, int floor, double metersPerUnit, bool zUp, double offsetX, double offsetZ)
    {
        if (new FileInfo(path).Length > 32 * 1024 * 1024)
            throw new InvalidDataException("Размер модели превышает 32 МБ.");
        var mesh = new Geometry();
        switch (Path.GetExtension(path).ToLowerInvariant())
        {
            case ".obj": ReadObj(path, mesh); break;
            case ".stl": ReadStl(path, mesh); break;
            case ".dxf": ReadDxf(path, mesh); zUp = true; break;
            case ".svg": ReadSvg(path, mesh); zUp = false; break;
            default: throw new InvalidDataException("Поддерживаются файлы OBJ, STL и DXF.");
        }
        var vertices = mesh.Vertices.Select(v => zUp
            ? new ModelVertex(v.X * metersPerUnit + offsetX, v.Z * metersPerUnit, -v.Y * metersPerUnit + offsetZ)
            : new ModelVertex(v.X * metersPerUnit + offsetX, v.Y * metersPerUnit, v.Z * metersPerUnit + offsetZ)).ToArray();
        var result = new ImportedModel(Path.GetFileName(path), floor, vertices, mesh.Lines.ToArray(), mesh.Triangles.ToArray());
        if (!result.IsValid(floor + 1))
            throw new InvalidDataException("В файле нет поддерживаемой геометрии либо координаты выходят за допустимый диапазон.");
        return result;
    }

    private static void ReadSvg(string path, Geometry mesh)
    {
        using var reader = System.Xml.XmlReader.Create(path, new System.Xml.XmlReaderSettings { DtdProcessing = System.Xml.DtdProcessing.Ignore, XmlResolver = null });
        var root = System.Xml.Linq.XDocument.Load(reader).Root ?? throw new InvalidDataException("Пустой SVG.");
        if (root.Name.LocalName != "svg")
            throw new InvalidDataException("Ожидается документ SVG.");
        void Walk(System.Xml.Linq.XElement element, System.Windows.Media.Matrix parent, int depth)
        {
            if (depth > 80)
                throw new InvalidDataException("Слишком глубокая структура SVG.");
            string Attr(string name, string fallback = "") => element.Attribute(name)?.Value ?? fallback;
            if (Attr("display") == "none" || Attr("visibility") == "hidden")
                return;
            var matrix = SvgMatrix(Attr("transform"));
            matrix.Append(parent);
            string kind = element.Name.LocalName;
            if (kind is "svg" or "g" or "a" or "switch")
            {
                foreach (var child in element.Elements())
                    Walk(child, matrix, depth + 1);
                return;
            }
            double At(string name) => SvgNumbers(Attr(name)).FirstOrDefault();
            Point3D Map(Point p)
            {
                var at = matrix.Transform(p);
                return new Point3D(at.X, 0, at.Y);
            }
            System.Windows.Media.Geometry? geometry = kind switch
            {
                "path" when Attr("d").Length > 0 => System.Windows.Media.Geometry.Parse(Attr("d")),
                "rect" when At("width") > 0 && At("height") > 0 =>
                    new System.Windows.Media.RectangleGeometry(new Rect(At("x"), At("y"), At("width"), At("height")), At("rx"), At("ry")),
                "circle" when At("r") > 0 => new System.Windows.Media.EllipseGeometry(new Point(At("cx"), At("cy")), At("r"), At("r")),
                "ellipse" when At("rx") > 0 && At("ry") > 0 => new System.Windows.Media.EllipseGeometry(new Point(At("cx"), At("cy")), At("rx"), At("ry")),
                "line" => new System.Windows.Media.LineGeometry(new Point(At("x1"), At("y1")), new Point(At("x2"), At("y2"))),
                _ => null
            };
            if (kind is "polyline" or "polygon")
            {
                double[] values = SvgNumbers(Attr("points"));
                for (int i = 2; i + 1 < values.Length; i += 2)
                    mesh.Segment(Map(new Point(values[i - 2], values[i - 1])), Map(new Point(values[i], values[i + 1])));
                if (kind == "polygon" && values.Length >= 6 && values.Length % 2 == 0)
                    mesh.Segment(Map(new Point(values[^2], values[^1])), Map(new Point(values[0], values[1])));
            }
            if (geometry is null)
                return;
            foreach (var figure in geometry.GetFlattenedPathGeometry(.15, System.Windows.Media.ToleranceType.Absolute).Figures)
            {
                Point3D first = Map(figure.StartPoint);
                Point3D before = first;
                void Add(Point p)
                {
                    Point3D after = Map(p);
                    mesh.Segment(before, after);
                    before = after;
                }
                foreach (var segment in figure.Segments)
                {
                    if (segment is System.Windows.Media.LineSegment line)
                        Add(line.Point);
                    if (segment is System.Windows.Media.PolyLineSegment polyline)
                        foreach (Point p in polyline.Points)
                            Add(p);
                }
                if (figure.IsClosed)
                    mesh.Segment(before, first);
            }
        }
        Walk(root, new System.Windows.Media.Matrix(), 0);
    }

    private static double[] SvgNumbers(string input) => System.Text.RegularExpressions.Regex.Matches(input,
        @"[-+]?(?:\d*\.\d+|\d+\.?\d*)(?:[eE][-+]?\d+)?").Select(match => Number(match.Value)).ToArray();

    private static System.Windows.Media.Matrix SvgMatrix(string input)
    {
        var result = new System.Windows.Media.Matrix();
        foreach (System.Text.RegularExpressions.Match match in System.Text.RegularExpressions.Regex.Matches(input, @"([A-Za-z]+)\s*\(([^)]*)\)"))
        {
            double[] a = SvgNumbers(match.Groups[2].Value);
            var transform = new System.Windows.Media.Matrix();
            switch (match.Groups[1].Value)
            {
                case "matrix" when a.Length == 6: transform = new(a[0], a[1], a[2], a[3], a[4], a[5]); break;
                case "translate" when a.Length is 1 or 2: transform.Translate(a[0], a.Length == 2 ? a[1] : 0); break;
                case "scale" when a.Length is 1 or 2: transform.Scale(a[0], a.Length == 2 ? a[1] : a[0]); break;
                case "rotate" when a.Length == 3: transform.RotateAt(a[0], a[1], a[2]); break;
                case "rotate" when a.Length == 1: transform.Rotate(a[0]); break;
                case "skewX" when a.Length == 1: transform.Skew(a[0], 0); break;
                case "skewY" when a.Length == 1: transform.Skew(0, a[0]); break;
            }
            result.Prepend(transform);
        }
        return result;
    }

    private sealed class Geometry
    {
        public List<Point3D> Vertices { get; } = [];
        public List<int> Lines { get; } = [];
        public List<int> Triangles { get; } = [];
        private readonly Dictionary<Point3D, int> indices = new();

        public void Segment(Point3D a, Point3D b)
        {
            if (a != b)
                Lines.AddRange([Vertex(a), Vertex(b)]);
            CheckLimit();
        }

        public void Triangle(Point3D a, Point3D b, Point3D c)
        {
            Triangles.AddRange([Vertex(a), Vertex(b), Vertex(c)]);
            CheckLimit();
        }

        private int Vertex(Point3D point)
        {
            if (indices.TryGetValue(point, out int index))
                return index;
            index = Vertices.Count;
            Vertices.Add(point);
            indices.Add(point, index);
            return index;
        }

        public void CheckLimit()
        {
            if (Vertices.Count > VertexLimit || Triangles.Count > VertexLimit || Lines.Count > VertexLimit * 2)
                throw new InvalidDataException("Слишком много элементов. Упростите геометрию перед экспортом.");
        }
    }

    private static double Number(string value)
    {
        if (!double.TryParse(value, NumberStyles.Float, CultureInfo.InvariantCulture, out double number) || !double.IsFinite(number))
            throw new InvalidDataException("Некорректное число в файле модели.");
        return number;
    }

    private static string[] Words(string line) => line.Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries);

    private static Point3D PointFrom(string[] words) => new(Number(words[1]), Number(words[2]), Number(words[3]));

    private static void ReadObj(string path, Geometry mesh)
    {
        foreach (string line in File.ReadLines(path))
        {
            string[] words = Words(line.Split('#', 2)[0]);
            if (words.Length == 0)
                continue;
            if (words[0] == "v" && words.Length >= 4)
                mesh.Vertices.Add(PointFrom(words));
            if (words[0] is "l" or "f")
            {
                int[] indices = words.Skip(1).Select(word =>
                {
                    if (!int.TryParse(word.Split('/', 2)[0], NumberStyles.Integer, CultureInfo.InvariantCulture, out int index) || index == 0)
                        throw new InvalidDataException("Некорректный индекс вершины OBJ.");
                    return index > 0 ? index - 1 : mesh.Vertices.Count + index;
                }).ToArray();
                if (words[0] == "l")
                    for (int i = 1; i < indices.Length; i++)
                        mesh.Lines.AddRange([indices[i - 1], indices[i]]);
                else
                    for (int i = 2; i < indices.Length; i++)
                        mesh.Triangles.AddRange([indices[0], indices[i - 1], indices[i]]);
            }
            mesh.CheckLimit();
        }
    }

    private static void ReadStl(string path, Geometry mesh)
    {
        using var stream = File.OpenRead(path);
        using var reader = new BinaryReader(stream);
        if (stream.Length >= 84)
        {
            stream.Position = 80;
            uint count = reader.ReadUInt32();
            if (stream.Length == 84 + 50L * count)
            {
                if (count > VertexLimit / 3)
                    throw new InvalidDataException("Модель STL содержит более 100 000 треугольников.");
                for (int i = 0; i < count; i++)
                {
                    stream.Position += 12;
                    Point3D ReadVertex() => new(reader.ReadSingle(), reader.ReadSingle(), reader.ReadSingle());
                    mesh.Triangle(ReadVertex(), ReadVertex(), ReadVertex());
                    reader.ReadUInt16();
                }
                return;
            }
        }
        var triangle = new List<Point3D>(3);
        foreach (string line in File.ReadLines(path))
        {
            string[] words = Words(line);
            if (words.Length != 4 || words[0] != "vertex")
                continue;
            triangle.Add(PointFrom(words));
            if (triangle.Count == 3)
            {
                mesh.Triangle(triangle[0], triangle[1], triangle[2]);
                triangle.Clear();
            }
        }
        if (triangle.Count > 0)
            throw new InvalidDataException("Неполный треугольник в STL.");
    }

    private static void ReadDxf(string path, Geometry mesh)
    {
        if (File.ReadLines(path).FirstOrDefault()?.StartsWith("AutoCAD Binary DXF", StringComparison.Ordinal) == true)
            throw new InvalidDataException("Сохраните чертёж в текстовом формате DXF.");
        using var reader = File.OpenText(path);
        var values = new List<(int Code, string Value)>();
        var polyline = new List<(Point3D Point, double Bulge)>();
        bool entities = false;
        bool readingPolyline = false;
        bool closed = false;
        string type = "";
        while (reader.ReadLine() is string codeText)
        {
            string value = reader.ReadLine()?.Trim() ?? throw new InvalidDataException("Неполный DXF.");
            if (!int.TryParse(codeText.Trim(), out int code))
                throw new InvalidDataException("Некорректный код группы DXF.");
            if (code != 0)
            {
                values.Add((code, value));
                continue;
            }
            if (type == "SECTION")
                entities = values.Any(pair => pair == (2, "ENTITIES"));
            if (entities)
            {
                double Get(int key, double fallback = 0)
                {
                    var entry = values.Find(pair => pair.Code == key);
                    return entry.Value is null ? fallback : Number(entry.Value);
                }
                Point3D PointOf(int key) => new(Get(key), Get(key + 10), 0);
                switch (type)
                {
                    case "LINE": mesh.Segment(PointOf(10), PointOf(11)); break;
                    case "CIRCLE":
                    case "ARC":
                        double start = type == "ARC" ? Get(50) : 0;
                        double sweep = type == "ARC" ? (Get(51) - start + 360) % 360 : 360;
                        Arc(mesh, PointOf(10), Get(40), start * Math.PI / 180, sweep * Math.PI / 180);
                        break;
                    case "LWPOLYLINE":
                        var points = new List<(Point3D, double)>();
                        foreach (var (group, item) in values)
                        {
                            if (group == 10)
                                points.Add((new Point3D(Number(item), 0, 0), 0));
                            else if (points.Count > 0 && group == 20)
                                points[^1] = (new Point3D(points[^1].Item1.X, Number(item), 0), points[^1].Item2);
                            else if (points.Count > 0 && group == 42)
                                points[^1] = (points[^1].Item1, Number(item));
                        }
                        AddPolyline(mesh, points, ((int)Get(70) & 1) != 0);
                        break;
                    case "POLYLINE":
                        polyline.Clear();
                        int flags = (int)Get(70);
                        readingPolyline = (flags & (16 | 64)) == 0;
                        closed = (flags & 1) != 0;
                        break;
                    case "VERTEX" when readingPolyline: polyline.Add((PointOf(10), Get(42))); break;
                    case "SEQEND" when readingPolyline:
                        AddPolyline(mesh, polyline, closed);
                        readingPolyline = false;
                        break;
                    case "ENDSEC": entities = false; break;
                }
            }
            type = value;
            values.Clear();
        }
    }

    private static void AddPolyline(Geometry mesh, List<(Point3D Point, double Bulge)> points, bool closed)
    {
        int segments = closed ? points.Count : points.Count - 1;
        for (int i = 0; i < segments; i++)
        {
            var (a, bulge) = points[i];
            var b = points[(i + 1) % points.Count].Point;
            if (a == b || Math.Abs(bulge) < 1e-8)
            {
                mesh.Segment(a, b);
                continue;
            }
            var delta = b - a;
            double sweep = 4 * Math.Atan(bulge);
            var center = a + delta * .5 + new Vector3D(-delta.Y, delta.X, 0) * ((1 / bulge - bulge) / 4);
            Arc(mesh, center, (a - center).Length, Math.Atan2(a.Y - center.Y, a.X - center.X), sweep);
        }
    }

    private static void Arc(Geometry mesh, Point3D center, double radius, double start, double sweep)
    {
        if (radius <= 0 || !double.IsFinite(radius) || !double.IsFinite(sweep))
            return;
        Point3D At(double angle) => center + new Vector3D(radius * Math.Cos(angle), radius * Math.Sin(angle), 0);
        int count = Math.Clamp((int)Math.Ceiling(Math.Abs(sweep) * 18), 1, 160);
        Point3D before = At(start);
        for (int i = 1; i <= count; i++)
        {
            Point3D after = At(start + sweep * i / count);
            mesh.Segment(before, after);
            before = after;
        }
    }
}

using System.IO;
using System.Windows;
using System.Windows.Input;

namespace EvacPlan;

internal sealed partial class Editor
{
    private static class SmokeTest
    {
        public static void TraceFile(string path)
        {
            ImportedModel model = ReferenceFiles.Read(path, 0, .0313, false, 0, 0, null, null, null, 1);
            Element[] walls = FloorImageTrace.Extract(model, .35, 120, 4);
            foreach (var wall in walls)
                Console.WriteLine($"{wall.X / .0313:0.#},{wall.Z / .0313:0.#} → {wall.ToX / .0313:0.#},{wall.ToZ / .0313:0.#} · {wall.Thickness / .0313:0.#} px{(wall.TraceWindow ? " WINDOW" : "")}");
        }
        public static void Run()
        {
            var editor = new Editor();
            var workspace = (FrameworkElement)editor.Content;
            workspace.Measure(new Size(1040, 700));
            workspace.Arrange(new Rect(0, 0, 1040, 700));

            editor.SetTool(Tool.Wall);
            editor.Click(new Point(-3, 0), null);
            editor.Click(new Point(3, 0), null);
            Element wall = editor.Elements.Single();

            editor.SetView(true);
            var canvas = editor.canvas;
            Check(canvas.TryProject(new Point(canvas.ActualWidth / 2, canvas.ActualHeight / 2), out Point center));
            Check(((Vector)center).Length < 1e-8);
            editor.SetTool(Tool.Exit);
            editor.Click(center, wall);
            Check(editor.Elements.Count == 2);
            var spans = PlanCanvas.WallSpans(wall, editor.Elements).ToArray();
            Check(spans.Length == 2 && Math.Abs(spans[1].From - spans[0].To - 1.0 / 6) < 1e-8);
            Check(Plan.Parse(editor.Plan.Serialize()).Floors[0].SequenceEqual(editor.Elements));

            editor.Delete();
            Check(editor.Elements.Count == 1);
            editor.Restore(editor.undo, editor.redo);
            Check(editor.Elements.Count == 2);
            editor.Restore(editor.redo, editor.undo);
            Check(editor.Elements.Count == 1);

            editor.AddFloor();
            editor.SetFloor(0);
            editor.SetTool(Tool.Stair);
            editor.Click(new Point(0, 1), null);
            editor.Click(new Point(0, 5), null);
            editor.SetOverview(true);
            editor.SetView(false);
            Check(Plan.Parse(editor.Plan.Serialize()).Floors[0].Last().Kind == Tool.Stair);

            Check(Plan.Parse("""{"Floors":[[{"Kind":1,"X":0,"Z":0,"ToX":1,"ToZ":0}]]}""")
                .Floors[0][0] is { Height: 2.8, Thickness: .19 });
            editor.SetTool(Tool.Door);
            var oldWall = editor.Elements.First();
            editor.Click(new Point(0, 0), oldWall);
            var resized = Plan.Segment(Tool.Wall, new Point(40, 0), new Point(40, 8)) with { Height = 4, Thickness = .28 };
            editor.Plan.GridRadius = 60;
            editor.ResizeWall(oldWall, resized, new Vector(0, 1));
            Check(Plan.ContainsOpening(resized, editor.Elements.Last()));
            Check(Plan.Parse(editor.Plan.Serialize()).Floors[0][0] == resized);
            CheckImports(editor);
            CheckTransforms(editor);
            CheckSelectionAndAlignment(editor);
            CheckConstructionAndTracing(editor);
            CheckWindows(editor);
        }

        private static void CheckWindows(Editor editor)
        {
            editor.Load(new Plan(), null);
            var wall = Plan.Segment(Tool.Wall, new Point(0, 0), new Point(6, 0));
            editor.Insert(wall);
            editor.SetTool(Tool.Window);
            editor.Click(new Point(2, 0), null);
            var window = editor.Elements.Last();
            Check(window.Kind == Tool.Window && Plan.FitsOpening(wall, window));
            Check(Math.Abs((window.End - window.Start).Length - 1.2) < 1e-8);
            Check(PlanCanvas.WallSpans(wall, editor.Elements).Count() == 2);
            editor.AddOpening(Tool.Door, new Point(2.4, 0), wall);
            Check(editor.Elements.Count == 2);
            editor.SetView(true);
            var rotated = Plan.Segment(Tool.Wall, new Point(0, 0), new Point(0, 8));
            editor.ResizeWall(wall, rotated, new Vector(0, 1), scaleOpenings: true);
            var restored = Plan.Parse(editor.Plan.Serialize()).Floors[0];
            Check(restored[1].Height == window.Height && restored[1].Sill == window.Sill
                && Plan.FitsOpening(restored[0], restored[1]));
            editor.Delete();
            Check(editor.Elements.Count == 0);
            editor.Restore(editor.undo, editor.redo);
            Check(editor.Elements.Count == 2);
        }

        private static void CheckConstructionAndTracing(Editor editor)
        {
            editor.Load(new Plan(), null);
            editor.SetView(false);
            editor.SetTool(Tool.Wall);
            editor.Click(new Point(0, 0), null);
            editor.PreviewConstruction(new Point(4, 0));
            Check(editor.canvas.ConstructionPreview?.End == new Point(4, 0));
            editor.Click(new Point(4, 0), null);
            editor.Click(new Point(4, 4), null);
            Check(editor.Elements.Count == 2 && editor.Elements[1].Start == editor.Elements[0].End);
            Check(editor.EndConstruction() && editor.canvas.Anchor is null);
            editor.SetTool(Tool.Stair);
            editor.stairWidth = 1.4;
            editor.Click(new Point(7, 1), null);
            editor.Click(new Point(7, 5), null);
            Check(editor.Plan.Floors.Count == 2 && editor.Plan.IncomingStairs(1).Single().StairWidth == 1.4);
            editor.SetFloor(1);
            editor.SetView(true);
            var restored = Plan.Parse(editor.Plan.Serialize());
            Check(restored.Floors[1].Count == 0 && restored.IncomingStairs(1).Single().End == new Point(7, 5));
            editor.Restore(editor.undo, editor.redo);
            Check(editor.Plan.Floors.Count == 1);
            editor.Restore(editor.redo, editor.undo);
            Check(editor.Plan.IncomingStairs(1).Count() == 1);

            const int width = 100;
            const int height = 80;
            var pixels = Enumerable.Repeat((byte)255, width * height * 4).ToArray();
            for (int row = 0; row < height; row++)
            for (int col = 0; col < width; col++)
            {
                bool horizontal = col is >= 6 and < 92 && (row is >= 8 and < 12 || row is >= 65 and < 69);
                bool vertical = row is >= 8 and < 69 && (col is >= 6 and < 10 || col is >= 88 and < 92);
                if (horizontal || vertical)
                    Array.Clear(pixels, (row * width + col) * 4, 3);
            }
            var bitmap = System.Windows.Media.Imaging.BitmapSource.Create(width, height, 96, 96,
                System.Windows.Media.PixelFormats.Bgra32, null, pixels, width * 4);
            var encoder = new System.Windows.Media.Imaging.PngBitmapEncoder();
            encoder.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(bitmap));
            using var stream = new MemoryStream();
            encoder.Save(stream);
            var image = new ImportedModel("план.png", 1, [new(0, 0, 0), new(10, 0, 0), new(10, 0, 8), new(0, 0, 8)], [], [])
                { ImagePng = stream.ToArray() };
            var walls = FloorImageTrace.Extract(image, 2, 100, 2);
            Check(walls.Length == 4 && walls.All(wall => Math.Abs(wall.Thickness - .4) < 1e-8));
            editor.SetFloor(1);
            editor.SetView(false);
            editor.trace = new TraceDraft(null, image, walls);
            editor.AcceptTrace();
            Check(editor.Elements.Count == 4 && editor.Plan.References.Single().ImagePng is not null);
            editor.Restore(editor.undo, editor.redo);
            Check(editor.Elements.Count == 0 && editor.Plan.References.Count == 0);
        }

        private static void CheckSelectionAndAlignment(Editor editor)
        {
            editor.Load(new Plan(), null);
            editor.SetView(false);
            editor.Insert(Plan.Segment(Tool.Wall, new Point(-5, 1), new Point(5, 1)));
            Element first = editor.Elements[0];
            editor.SetTool(Tool.Door);
            editor.AddOpening(Tool.Door, new Point(0, 1), first);
            editor.Insert(Plan.Segment(Tool.Wall, new Point(-5, 4), new Point(5, 4)));
            Check(editor.canvas.ScreenPoint(new Point(-4, 0), 0, out Point a));
            Check(editor.canvas.ScreenPoint(new Point(-2, 5), 0, out Point b));
            editor.SelectBox(new Rect(a, b), false);
            Check(editor.canvas.Selection.Count == 2);
            var group = editor.GroupForTransform();
            editor.ApplyGroup(group, group.Select(e => e with { Thickness = .42 }).ToArray());
            Check(editor.Elements.Where(e => e.Kind == Tool.Wall).All(e => e.Thickness == .42));
            group = editor.GroupForTransform();
            Point pivot = CenterOf(group);
            editor.transform = new TransformMode(Key.G, pivot, pivot, group[0], null) { Group = group, Axis = Key.Z, Number = "2.5" };
            editor.PreviewTransform(pivot);
            editor.FinishTransform();
            Check(editor.Elements[0].Z == -1.5 && editor.Elements[0].Thickness == .42 && editor.canvas.Selection.Count == 2);
            Check(Plan.ContainsOpening(editor.Elements[0], editor.Elements[1]));
            Check(NearestAngle(-46) == 315 && NearestAngle(27) == 30);
            Check(AngleDirection(90).Y == -1);
            editor.SetTool(Tool.Wall);
            editor.Click(new Point(1, 8), null);
            editor.canvas.WallAxis = Key.X;
            editor.Click(new Point(3, 9), null);
            Check(editor.Elements.Last().End == new Point(3, 8));
            Check(Plan.Parse(editor.Plan.Serialize()).Floors[0].Count == 4);
        }

        private static void CheckTransforms(Editor editor)
        {
            editor.SetView(false);
            editor.SetFloor(0);
            editor.SetTool(Tool.Wall);
            Point start = new(750.123, 16.456);
            editor.Click(start, null);
            editor.Click(new Point(754.123, 16.456), null);
            Element wall = editor.Elements.Last();
            Check(wall.Start == start && editor.Plan.Inside(start));
            Point center = start + new Vector(2, 0);
            foreach (var (key, before, after) in new (Key, Point, Point)[]
            {
                (Key.G, center, center + new Vector(1, 0)),
                (Key.R, center + new Vector(3, 0), center + new Vector(0, 3)),
                (Key.S, center + new Vector(1, 0), center + new Vector(2, 0))
            })
            {
                editor.transform = new TransformMode(key, before, center, wall, null);
                editor.PreviewTransform(after);
                Check(ReferenceEquals(editor.Elements.Last(), wall));
                editor.FinishTransform();
                var moved = editor.Elements.Last();
                if (key == Key.G) Check(Math.Abs(moved.X - start.X - 1) < 1e-8);
                if (key == Key.R) Check(Math.Abs(moved.ToX - moved.X) < 1e-8);
                if (key == Key.S) Check(Math.Abs((moved.End - moved.Start).Length - 8) < 1e-8);
                editor.Restore(editor.undo, editor.redo);
            }
            editor.SetTool(Tool.Arc);
            int size = editor.Elements.Count;
            var middle = new Point(4.12, 8.25);
            editor.Click(new Point(3, 7), null);
            editor.Click(middle, null);
            editor.Click(new Point(5, 7), null);
            Check(editor.Elements.Count > size + 2 && editor.Elements.Skip(size).Any(item => item.End == middle));
            Check(Plan.Parse(editor.Plan.Serialize()).Floors[0].Count == editor.Elements.Count);
        }

        private static void CheckImports(Editor editor)
        {
            string directory = Path.Combine(Path.GetTempPath(), $"EvacPlan-test-{Guid.NewGuid():N}");
            Directory.CreateDirectory(directory);
            var paths = new List<string>();
            try
            {
                string Write(string name, string content)
                {
                    string path = Path.Combine(directory, name);
                    paths.Add(path);
                    File.WriteAllText(path, content);
                    return path;
                }
                string obj = Write("plan.obj", "v 0 0 0\nv 4 0 0\nv 0 3 0\nf -3 -2 -1\nl 1 2\n");
                string dxf = Write("drawing.dxf", "0\nSECTION\n2\nENTITIES\n0\nLINE\n10\n0\n20\n0\n11\n1000\n21\n2000\n0\nCIRCLE\n10\n0\n20\n0\n40\n1000\n0\nENDSEC\n0\nEOF\n");
                string stl = Write("part.stl", "solid part\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 0\nendloop\nendfacet\nendsolid part");
                string binaryStl = Path.Combine(directory, "binary.stl");
                paths.Add(binaryStl);
                using (var writer = new BinaryWriter(File.Create(binaryStl)))
                {
                    writer.Write(new byte[80]);
                    writer.Write(1u);
                    foreach (float number in new float[] { 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 1, 0 })
                        writer.Write(number);
                    writer.Write((ushort)0);
                }
                var building = ModelImport.Read(obj, 0, 2, false, 5, 6);
                var drawing = ModelImport.Read(dxf, 1, .001, false, 0, 0);
                var part = ModelImport.Read(stl, 1, 1, true, 0, 0);
                var binary = ModelImport.Read(binaryStl, 1, 1, true, 0, 0);
                string svg = Write("svg-plan.svg", """
                    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100">
                       <g transform="translate(10 5)"><path d="M 0,0 L 20,0 Q 30,0 30,10" /></g>
                    </svg>
                    """);
                var sketch = ReferenceFiles.Read(svg, 1, .1, false, 0, 0, null, null, null, 1);
                Check(sketch.Lines.Length > 2 && sketch.Vertices[0] == new ModelVertex(1, 0, .5));
                string png = Path.Combine(directory, "test.png");
                paths.Add(png);
                var image = System.Windows.Media.Imaging.BitmapSource.Create(2, 1, 96, 96,
                    System.Windows.Media.PixelFormats.Bgra32, null, new byte[] { 0, 0, 255, 255, 0, 255, 0, 128 }, 8);
                var encoder = new System.Windows.Media.Imaging.PngBitmapEncoder();
                encoder.Frames.Add(System.Windows.Media.Imaging.BitmapFrame.Create(image));
                using (var file = File.Create(png)) encoder.Save(file);
                var raster = ReferenceFiles.Read(png, 1, .5, false, 2, 3, null, null, null, 1);
                Check(raster.ImagePng is not null && raster.Vertices[2] == new ModelVertex(3, 0, 3.5));
                string tga = Path.Combine(directory, "test.tga");
                paths.Add(tga);
                File.WriteAllBytes(tga, [0, 0, 10, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0, 1, 0, 32, 40, 129, 0, 0, 255, 180]);
                var targa = ReferenceFiles.Read(tga, 1, .5, false, 2, 3, null, null, null, 1);
                Check(targa.Vertices.SequenceEqual(raster.Vertices));
                if (ReferenceFiles.FindExecutable("pdftoppm.exe") is { } poppler)
                {
                    string pdf = Write("page.pdf", TestPdf());
                    var page = ReferenceFiles.Read(pdf, 1, .001, false, 0, 0, null, null, poppler, 1);
                    Check(page.ImagePng is not null && Math.Abs(page.Vertices[2].X - 2.4) < 1e-8);
                }
                Check(building.Triangles.Length == 3 && building.Vertices[1] == new ModelVertex(13, 0, 6));
                Check(drawing.Lines.Length > 2 && drawing.Vertices[1] == new ModelVertex(1, 0, -2));
                Check(part.Triangles.Length == 3 && part.Vertices[2] == new ModelVertex(0, 0, -1));
                Check(binary.Vertices.SequenceEqual(part.Vertices));
                editor.Remember();
                editor.Plan.References.AddRange([building, drawing, part, binary, sketch, raster, targa]);
                editor.canvas.Fit(building);
                editor.SetView(true);
                var restored = Plan.Parse(editor.Plan.Serialize());
                Check(restored.GridRadius == 60 && restored.References.Count == 7 && restored.References[1].Floor == 1
                    && restored.References[5].ImagePng!.SequenceEqual(raster.ImagePng!));
                editor.Restore(editor.undo, editor.redo);
                Check(editor.Plan.References.Count == 0);
                editor.Restore(editor.redo, editor.undo);
                Check(editor.Plan.References.Count == 7);
            }
            finally
            {
                foreach (string path in paths)
                    File.Delete(path);
                Directory.Delete(directory);
            }
        }

        private static string TestPdf()
        {
            var content = new System.Text.StringBuilder("%PDF-1.4\n");
            int[] offsets = new int[4];
            string[] objects =
            [
                "<< /Type /Catalog /Pages 2 0 R >>",
                "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 120 60] /Contents 4 0 R >>",
                "<< /Length 16 >>\nstream\n0 0 50 50 re S\n\nendstream"
            ];
            for (int index = 0; index < objects.Length; index++)
            {
                offsets[index] = content.Length;
                content.Append($"{index + 1} 0 obj\n{objects[index]}\nendobj\n");
            }
            int xref = content.Length;
            content.Append("xref\n0 5\n0000000000 65535 f \n");
            foreach (int offset in offsets)
                content.Append($"{offset:0000000000} 00000 n \n");
            content.Append($"trailer\n<< /Size 5 /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n");
            return content.ToString();
        }

        private static void Check(bool passed)
        {
            if (!passed)
                throw new InvalidOperationException("Editor smoke test failed.");
        }
    }
}

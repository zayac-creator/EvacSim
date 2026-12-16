using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Media.Media3D;
using System.Windows.Media.Imaging;
using System.Runtime.CompilerServices;

namespace EvacPlan;

internal sealed class PlanCanvas : Grid
{
    private readonly PlanDrawing drawing;
    private readonly Viewport3D viewport = new() { ClipToBounds = true };
    private readonly PerspectiveCamera camera = new() { FieldOfView = 55 };
    private readonly ModelVisual3D gridVisual = new();
    private (double Width, double X, double Z, double Y, double Step)? gridState;
    private readonly Dictionary<Model3D, Element> sceneElements = new();
    private readonly ConditionalWeakTable<ImportedModel, StreamGeometry> outlines = new();
    private readonly ConditionalWeakTable<ImportedModel, Model3DGroup> referenceMeshes = new();
    private static readonly ConditionalWeakTable<ImportedModel, BitmapSource> pictures = new();
    private Point? dragStart;
    private Vector offset;
    private double scale = 32;
    private double yaw = 0.65;
    private double pitch = 0.85;
    private double cameraWidth = 29;
    private Vector3D spatialOffset;

    public Plan Model { get; set; } = new();
    public Tool ActiveTool { get; set; }
    private Element? selected;
    public Element? Selected
    {
        get => selected;
        set => SetSelection(value is null ? [] : [value], value);
    }
    public HashSet<Element> Selection { get; } = new(ReferenceEqualityComparer.Instance);
    public void SetSelection(IEnumerable<Element> elements, Element? active)
    {
        var items = elements.ToArray();
        Selection.Clear();
        Selection.UnionWith(items);
        selected = active is not null && Selection.Contains(active) ? active : items.LastOrDefault();
    }
    private Point? anchor;
    public Point? Anchor
    {
        get => anchor;
        set
        {
            anchor = value;
            if (value is null) WallAxis = Key.None;
        }
    }
    public Key WallAxis { get; set; }
    public Point? ArcThrough { get; set; }
    public int Floor { get; set; }
    public bool Spatial { get; set; }
    public bool Overview { get; set; }
    public Action<Point, Element?>? ClickPlan { get; set; }
    public Action<string?>? StatusChanged { get; set; }
    public Action<Point>? TransformMotion { get; set; }
    public Action? TransformCancel { get; set; }
    public Element[] PreviewElements { get; set; } = [];
    public Element? ConstructionPreview { get; set; }
    public Element[] TracedWalls { get; set; } = [];
    public ImportedModel? DraftImage { get; set; }
    public ImportedModel? DraftOriginal { get; set; }
    public Action<Point>? ConstructionMotion { get; set; }
    public Func<bool>? ConstructionCancel { get; set; }
    public Point? TransformPivot { get; set; }
    public Key TransformAxis { get; set; }
    public Action<Rect, bool>? BoxSelected { get; set; }
    public bool BoxArmed { get; set; }
    private Point? boxStart;
    private readonly Border selectionBox = new()
    {
        IsHitTestVisible = false, Visibility = Visibility.Collapsed,
        HorizontalAlignment = HorizontalAlignment.Left, VerticalAlignment = VerticalAlignment.Top,
        Background = BrushFor("#223789CA"), BorderBrush = BrushFor("#3789CA"), BorderThickness = new Thickness(1)
    };
    public Point[]? PreviewOutline { get; set; }
    public ImportedModel? SelectedReference { get; set; }
    public bool TransformActive { get; set; }

    private const string WallColor = "#334E69";
    private const string DoorColor = "#3F8FC5";
    private const string ExitColor = "#149568";
    private const string StairColor = "#7660BA";
    private const string SelectedColor = "#E58A21";
    private const string GridColor = "#D1DEEA";
    private const string MajorGridColor = "#A9BED2";
    private const string OriginColor = "#AA2756";
    private const string AxisX = "#B44C5F";
    private const string AxisZ = "#3E8963";
    private const string ReferenceColor = "#7994A5";

    public PlanCanvas()
    {
        ClipToBounds = true;
        Background = BrushFor("#F5F8FC");
        drawing = new PlanDrawing(this);
        Children.Add(drawing);
        Children.Add(viewport);
        Children.Add(selectionBox);
        viewport.Camera = camera;
        MouseLeftButtonDown += OnClick;
        MouseLeftButtonUp += EndBox;
        MouseRightButtonDown += BeginDrag;
        MouseRightButtonUp += EndDrag;
        LostMouseCapture += (_, _) => { dragStart = null; ClearBox(); };
        MouseMove += Drag;
        MouseWheel += Zoom;
    }

    public static Brush BrushFor(string hex)
    {
        var brush = new SolidColorBrush((Color)ColorConverter.ConvertFromString(hex));
        brush.Freeze();
        return brush;
    }

    private static string ColorFor(Tool tool) => tool switch
    {
        Tool.Door => DoorColor,
        Tool.Window => "#59A8BB",
        Tool.Exit => ExitColor,
        Tool.Stair => StairColor,
        _ => WallColor
    };

    public void ResetView()
    {
        offset = new Vector();
        spatialOffset = new Vector3D();
        scale = 32;
        yaw = 0.65;
        pitch = 0.85;
        cameraWidth = 29;
        Refresh();
    }

    public void Fit(ImportedModel model)
    {
        double minX = model.Vertices.Min(v => v.X);
        double maxX = model.Vertices.Max(v => v.X);
        double minZ = model.Vertices.Min(v => v.Z);
        double maxZ = model.Vertices.Max(v => v.Z);
        double minY = model.Vertices.Min(v => v.Y);
        double maxY = model.Vertices.Max(v => v.Y);
        double width = Math.Max(ActualWidth, 1);
        double height = Math.Max(ActualHeight, 1);
        double x = (minX + maxX) / 2;
        double z = (minZ + maxZ) / 2;
        scale = Math.Clamp(Math.Min(width / Math.Max(maxX - minX, 1), height / Math.Max(maxZ - minZ, 1)) * .8, .001, 160);
        offset = new Vector(-x * scale, -z * scale);
        cameraWidth = Math.Clamp(Math.Sqrt(Math.Pow(maxX - minX, 2) + Math.Pow(maxZ - minZ, 2) + Math.Pow(maxY - minY, 2))
            * 1.35 * Math.Max(1, width / height), 4, 500_000);
        spatialOffset = new Vector3D(x, (minY + maxY) / 2, z);
        Refresh();
    }

    public void Refresh()
    {
        viewport.Visibility = Spatial ? Visibility.Visible : Visibility.Collapsed;
        drawing.Visibility = Spatial ? Visibility.Collapsed : Visibility.Visible;
        if (Spatial)
            BuildScene();
        else
            drawing.InvalidateVisual();
    }

    private Point Center => new Point(ActualWidth / 2, ActualHeight / 2) + offset;
    private Point Screen(Point planPoint) => Center + (Vector)planPoint * scale;
    private Point Ground(Point screenPoint) => (Point)((screenPoint - Center) / scale);

    private void OnClick(object sender, MouseButtonEventArgs e)
    {
        if (dragStart is not null)
            return;
        Point position = e.GetPosition(this);
        if (TransformActive)
        {
            if (TryPointer(position, out Point target))
                TransformMotion?.Invoke(target);
            ClickPlan?.Invoke(default, null);
            return;
        }
        if (ActiveTool == Tool.Select)
        {
            boxStart = position;
            CaptureMouse();
            return;
        }
        ClickAt(position);
    }

    private void EndBox(object sender, MouseButtonEventArgs e)
    {
        if (boxStart is not Point start)
            return;
        Point end = e.GetPosition(this);
        bool box = BoxArmed || (start - end).Length >= 5;
        Rect area = new(start, end);
        ClearBox();
        ReleaseMouseCapture();
        BoxArmed = false;
        if (box && area.Width > 1 && area.Height > 1)
            BoxSelected?.Invoke(area, Keyboard.Modifiers.HasFlag(ModifierKeys.Shift));
        else
            ClickAt(end);
    }

    private void ClearBox()
    {
        boxStart = null;
        selectionBox.Visibility = Visibility.Collapsed;
    }

    private void ClickAt(Point position)
    {
        if (!Spatial)
        {
            ClickPlan?.Invoke(Ground(position), null);
            return;
        }

        RayMeshGeometry3DHitTestResult? closest = null;
        VisualTreeHelper.HitTest(viewport, null, result =>
        {
            if (result is RayMeshGeometry3DHitTestResult hit && sceneElements.ContainsKey(hit.ModelHit)
                && (closest is null || hit.DistanceToRayOrigin < closest.DistanceToRayOrigin))
                closest = hit;
            return HitTestResultBehavior.Continue;
        }, new PointHitTestParameters(position));

        if (closest is not null && (ActiveTool == Tool.Select || Plan.IsOpening(ActiveTool)))
        {
            ClickPlan?.Invoke(new Point(closest.PointHit.X, closest.PointHit.Z), sceneElements[closest.ModelHit]);
            return;
        }

        if (TryProject(position, out Point planPoint))
            ClickPlan?.Invoke(planPoint, null);
        else
            StatusChanged?.Invoke("Не удалось определить точку на активном этаже.");
    }

    public bool ScreenPoint(Point point, double elevation, out Point screen)
    {
        screen = Screen(point);
        if (!Spatial)
            return true;
        var forward = camera.LookDirection;
        forward.Normalize();
        var right = Vector3D.CrossProduct(forward, camera.UpDirection);
        right.Normalize();
        var up = Vector3D.CrossProduct(right, forward);
        Vector3D relative = new Point3D(point.X, Floor * Plan.LevelHeight + elevation, point.Y) - camera.Position;
        double depth = Vector3D.DotProduct(forward, relative);
        if (depth <= camera.NearPlaneDistance)
            return false;
        double unit = ActualWidth / (2 * Math.Tan(camera.FieldOfView * Math.PI / 360) * depth);
        screen = new Point(ActualWidth / 2 + Vector3D.DotProduct(right, relative) * unit,
            ActualHeight / 2 - Vector3D.DotProduct(up, relative) * unit);
        return true;
    }

    public bool NearOnScreen(Point a, Point b, double pixels) => ScreenPoint(a, 0, out Point first)
        && ScreenPoint(b, 0, out Point second) && (first - second).Length <= pixels;

    public bool PointerOnFloor(out Point point)
    {
        Point mouse = Mouse.GetPosition(this);
        if (mouse.X < 0 || mouse.Y < 0 || mouse.X > ActualWidth || mouse.Y > ActualHeight)
        {
            point = default;
            return false;
        }
        return TryPointer(mouse, out point);
    }

    private bool TryPointer(Point screen, out Point point)
    {
        if (Spatial)
            return TryProject(screen, out point);
        point = Ground(screen);
        return true;
    }

    internal bool TryProject(Point position, out Point planPoint)
    {
        planPoint = default;
        if (ActualWidth <= 0)
            return false;
        var direction = camera.LookDirection;
        direction.Normalize();
        var right = Vector3D.CrossProduct(direction, camera.UpDirection);
        right.Normalize();
        var up = Vector3D.CrossProduct(right, direction);
        double units = 2 * Math.Tan(camera.FieldOfView * Math.PI / 360) / ActualWidth;
        direction += right * ((position.X - ActualWidth / 2) * units) + up * ((ActualHeight / 2 - position.Y) * units);
        Point3D origin = camera.Position;
        double distance = (Floor * Plan.LevelHeight - origin.Y) / direction.Y;
        if (distance < 0 || !double.IsFinite(distance))
            return false;
        Point3D point = origin + direction * distance;
        planPoint = new Point(point.X, point.Z);
        return true;
    }

    private void BeginDrag(object sender, MouseButtonEventArgs e)
    {
        if (TransformActive)
        {
            TransformCancel?.Invoke();
            e.Handled = true;
            return;
        }
        if (ConstructionCancel?.Invoke() == true)
        {
            e.Handled = true;
            return;
        }
        dragStart = e.GetPosition(this);
        CaptureMouse();
        e.Handled = true;
    }

    private void EndDrag(object sender, MouseButtonEventArgs e)
    {
        dragStart = null;
        ReleaseMouseCapture();
        e.Handled = true;
    }

    private void Drag(object sender, MouseEventArgs e)
    {
        if (boxStart is Point start)
        {
            Rect bounds = new(start, e.GetPosition(this));
            selectionBox.Margin = new Thickness(Math.Max(0, bounds.X), Math.Max(0, bounds.Y), 0, 0);
            selectionBox.Width = bounds.Width;
            selectionBox.Height = bounds.Height;
            selectionBox.Visibility = Visibility.Visible;
            return;
        }
        if (TransformActive && TryPointer(e.GetPosition(this), out Point target))
        {
            TransformMotion?.Invoke(target);
            return;
        }
        if (dragStart is not Point before)
        {
            if (Anchor is not null && TryPointer(e.GetPosition(this), out Point point))
                ConstructionMotion?.Invoke(point);
            return;
        }
        var position = e.GetPosition(this);
        Vector delta = position - before;
        dragStart = position;
        if (Spatial)
        {
            if (Keyboard.Modifiers.HasFlag(ModifierKeys.Shift) && ActualWidth > 0)
            {
                Vector3D direction = camera.LookDirection;
                direction.Normalize();
                Vector3D right = Vector3D.CrossProduct(direction, camera.UpDirection);
                right.Normalize();
                Vector3D up = Vector3D.CrossProduct(right, direction);
                spatialOffset += (-right * delta.X + up * delta.Y) * (cameraWidth / ActualWidth);
            }
            else
            {
                yaw -= delta.X * 0.008;
                pitch = Math.Clamp(pitch + delta.Y * 0.008, 0.23, 1.48);
            }
            UpdateCamera();
        }
        else
        {
            offset += delta;
            drawing.InvalidateVisual();
        }
    }

    private void Zoom(object sender, MouseWheelEventArgs e)
    {
        double factor = Math.Pow(1.18, e.Delta / 120.0);
        if (Spatial)
        {
            cameraWidth = Math.Clamp(cameraWidth / factor, 4, 500_000);
            UpdateCamera();
        }
        else
        {
            Point cursor = e.GetPosition(this);
            Point world = Ground(cursor);
            scale = Math.Clamp(scale * factor, .001, 160);
            offset += cursor - Screen(world);
            drawing.InvalidateVisual();
        }
        e.Handled = true;
    }

    private void UpdateCamera()
    {
        var target = new Point3D(0, Floor * Plan.LevelHeight, 0) + spatialOffset;
        double distance = cameraWidth / (2 * Math.Tan(camera.FieldOfView * Math.PI / 360));
        var arm = new Vector3D(Math.Sin(yaw) * Math.Cos(pitch), Math.Sin(pitch), Math.Cos(yaw) * Math.Cos(pitch)) * distance;
        camera.Position = target + arm;
        camera.LookDirection = -arm;
        camera.UpDirection = new Vector3D(0, 1, 0);
        camera.NearPlaneDistance = .04;
        camera.FarPlaneDistance = Math.Max(400, distance * 20 + Math.Abs(spatialOffset.Y));
        var state = (cameraWidth, spatialOffset.X, spatialOffset.Z, Floor * Plan.LevelHeight, Model.GridStep);
        if (gridState != state)
        {
            gridVisual.Content = BuildGrid(state.Item4);
            gridState = state;
        }
    }

    internal static IEnumerable<(double From, double To)> WallSpans(Element wall, IReadOnlyList<Element> floor)
    {
        double cursor = 0;
        foreach (var opening in floor.Where(e => Plan.ContainsOpening(wall, e))
            .Select(e => (A: Plan.Fraction(wall, e.Start), B: Plan.Fraction(wall, e.End)))
            .Select(e => (From: Math.Clamp(Math.Min(e.A, e.B), 0, 1), To: Math.Clamp(Math.Max(e.A, e.B), 0, 1)))
            .OrderBy(e => e.From))
        {
            if (opening.From > cursor)
                yield return (cursor, opening.From);
            cursor = Math.Max(cursor, opening.To);
        }
        if (cursor < 1)
            yield return (cursor, 1);
    }

    private void BuildScene()
    {
        viewport.Children.Clear();
        sceneElements.Clear();
        UpdateCamera();
        viewport.Children.Add(gridVisual);
        var scene = new Model3DGroup();
        scene.Children.Add(new AmbientLight(Color.FromRgb(176, 184, 198)));
        scene.Children.Add(new DirectionalLight(Colors.White, new Vector3D(-1, -2, -1)));
        double ground = Floor * Plan.LevelHeight;

        int from = Overview ? 0 : Floor;
        int to = Overview ? Model.Floors.Count : Floor + 1;
        foreach (var item in Model.References.Where(item => item.Floor >= from && item.Floor < to && !item.PlanOnly))
            scene.Children.Add(referenceMeshes.GetValue(item, BuildReference));
        for (int index = from; index < to; index++)
        {
            double y = index * Plan.LevelHeight;
            var elements = Model.Floors[index];
            foreach (var element in elements)
                AddElement(scene, element, elements, y, index == Floor);
        }
        foreach (var incoming in Model.IncomingStairs(Floor))
        {
            if (!Overview)
                AddElement(scene, incoming, [], ground - Plan.LevelHeight, false, "#AD9AD2");
            Vector axis = incoming.End - incoming.Start;
            axis.Normalize();
            AddMesh(scene, Box(incoming.End, incoming.End + axis * .28, ground + .012, ground + .065, incoming.StairWidth), StairColor);
        }
        AddMesh(scene, Box(new Point(-.14, 0), new Point(.14, 0), ground + .045, ground + .12, .28), OriginColor);
        if (Anchor is Point anchor)
            AddMesh(scene, Box(anchor - new Vector(.13, 0), anchor + new Vector(.13, 0), ground, ground + .24, .25), SelectedColor);
        if (ArcThrough is Point through)
            AddMesh(scene, Box(through - new Vector(.10, 0), through + new Vector(.10, 0), ground, ground + .20, .20), SelectedColor);
        foreach (var preview in PreviewElements)
            AddElement(scene, preview, [], ground + .015, false, SelectedColor);
        if (ConstructionPreview is { } construction)
            AddElement(scene, construction, [], ground + .015, false, SelectedColor);
        if ((TransformPivot ?? (WallAxis != Key.None ? Anchor : null)) is Point pivot)
        {
            Key guide = TransformPivot is null ? WallAxis : TransformAxis;
            AddMesh(scene, Box(pivot - new Vector(.12, 0), pivot + new Vector(.12, 0), ground + .02, ground + .08, .24), SelectedColor);
            if (guide is Key.X or Key.Z)
            {
                var direction = guide == Key.X ? new Vector(1, 0) : new Vector(0, 1);
                AddMesh(scene, Box(pivot - direction * cameraWidth, pivot + direction * cameraWidth, ground + .035, ground + .055, .03),
                    guide == Key.X ? AxisX : AxisZ);
            }
        }
        Point[]? outline = PreviewOutline;
        if (outline is null && SelectedReference is { } selection)
            outline = [selection.Bounds.TopLeft, selection.Bounds.TopRight, selection.Bounds.BottomRight, selection.Bounds.BottomLeft];
        if (outline is { Length: > 0 })
            for (int i = 0; i < outline.Length; i++)
                AddMesh(scene, Box(outline[i], outline[(i + 1) % outline.Length], ground + .02, ground + .06, .05), SelectedColor);
        viewport.Children.Add(new ModelVisual3D { Content = scene });
    }

    private Model3DGroup BuildGrid(double y)
    {
        var scene = new Model3DGroup();
        var levels = Enumerable.Range(0, 5).Select(_ => new MeshGeometry3D()).ToArray();
        double step = Model.GridStep;
        while (step * 180 < cameraWidth)
            step *= 5;
        while (step * 12 > cameraWidth && step > .0001)
            step /= 5;
        double extent = Math.Max(30, cameraWidth * 4);
        while (extent / step > 140)
            step *= 5;
        double thickness = Math.Max(.007, cameraWidth * .001);
        double x = spatialOffset.X;
        double z = spatialOffset.Z;
        const int chunks = 12;
        void Stripe(bool acrossX, double position)
        {
            double start = (acrossX ? x : z) - extent;
            for (int segment = 0; segment < chunks; segment++)
            {
                double a = start + extent * 2 * segment / chunks;
                double b = start + extent * 2 * (segment + 1) / chunks;
                double distance = Math.Max(Math.Abs(position - (acrossX ? z : x)), Math.Abs((a + b) / 2 - (acrossX ? x : z))) / extent;
                bool major = Math.Abs(position / (step * 5) - Math.Round(position / (step * 5))) < 1e-6;
                int tone = Math.Clamp((int)(distance * 5) - (major ? 1 : 0), 0, 4);
                AddBox(levels[tone], acrossX ? new Point(a, position) : new Point(position, a),
                    acrossX ? new Point(b, position) : new Point(position, b), y - .025, y - .013, thickness);
            }
        }
        for (int i = (int)Math.Ceiling((z - extent) / step); i <= Math.Floor((z + extent) / step); i++)
            if (i != 0) Stripe(true, i * step);
        for (int i = (int)Math.Ceiling((x - extent) / step); i <= Math.Floor((x + extent) / step); i++)
            if (i != 0) Stripe(false, i * step);
        string[] shades = ["#ABB9C9", "#BBC9D7", "#CDD6E0", "#E0E7EE", "#EFF3F8"];
        for (int i = 0; i < shades.Length; i++)
            scene.Children.Add(new GeometryModel3D(levels[i], new EmissiveMaterial(BrushFor(shades[i]))));
        if (Math.Abs(z) <= extent)
            scene.Children.Add(new GeometryModel3D(Box(new Point(x - extent, 0), new Point(x + extent, 0), y - .024, y - .011, thickness * 1.6), new EmissiveMaterial(BrushFor(AxisX))));
        if (Math.Abs(x) <= extent)
            scene.Children.Add(new GeometryModel3D(Box(new Point(0, z - extent), new Point(0, z + extent), y - .024, y - .011, thickness * 1.6), new EmissiveMaterial(BrushFor(AxisZ))));
        scene.Freeze();
        return scene;
    }

    private static Model3DGroup BuildReference(ImportedModel item)
    {
        var scene = new Model3DGroup();
        double ground = item.Floor * Plan.LevelHeight;
        if (item.ImagePng is not null)
        {
            var texture = new MeshGeometry3D
            {
                Positions = new Point3DCollection(item.Vertices.Select(v => new Point3D(v.X, v.Y + ground + .005, v.Z))),
                TriangleIndices = new Int32Collection([0, 2, 1, 0, 3, 2]),
                TextureCoordinates = new PointCollection([new(0, 0), new(1, 0), new(1, 1), new(0, 1)])
            };
            var paint = new EmissiveMaterial(new ImageBrush(Picture(item)));
            scene.Children.Add(new GeometryModel3D(texture, paint) { BackMaterial = paint });
            scene.Freeze();
            return scene;
        }
        var material = new DiffuseMaterial(BrushFor(ReferenceColor));
        if (item.Triangles.Length > 0)
        {
            var geometry = new MeshGeometry3D
            {
                Positions = new Point3DCollection(item.Vertices.Select(v => new Point3D(v.X, v.Y + ground, v.Z))),
                TriangleIndices = new Int32Collection(item.Triangles)
            };
            var surface = new GeometryModel3D(geometry, material) { BackMaterial = material };
            surface.Freeze();
            scene.Children.Add(surface);
        }
        if (item.Lines.Length == 0)
        {
            scene.Freeze();
            return scene;
        }
        var lines = new MeshGeometry3D();
        int[] face = [0, 1, 2, 0, 2, 3];
        for (int i = 0; i < item.Lines.Length; i += 2)
        {
            ModelVertex a = item.Vertices[item.Lines[i]];
            ModelVertex b = item.Vertices[item.Lines[i + 1]];
            var side = new Vector(b.Z - a.Z, a.X - b.X);
            if (side.LengthSquared < 1e-12)
                side = new Vector(1, 0);
            side.Normalize();
            side *= .018;
            int start = lines.Positions.Count;
            lines.Positions.Add(new Point3D(a.X + side.X, a.Y + ground + .02, a.Z + side.Y));
            lines.Positions.Add(new Point3D(a.X - side.X, a.Y + ground + .02, a.Z - side.Y));
            lines.Positions.Add(new Point3D(b.X - side.X, b.Y + ground + .02, b.Z - side.Y));
            lines.Positions.Add(new Point3D(b.X + side.X, b.Y + ground + .02, b.Z + side.Y));
            foreach (int index in face)
                lines.TriangleIndices.Add(start + index);
        }
        var model = new GeometryModel3D(lines, material) { BackMaterial = material };
        model.Freeze();
        scene.Children.Add(model);
        scene.Freeze();
        return scene;
    }

    private static BitmapSource Picture(ImportedModel item) => pictures.GetValue(item, file =>
    {
        var image = ReferenceFiles.OpenStoredImage(file.ImagePng!);
        image.Freeze();
        return image;
    });

    private static StreamGeometry Outline(ImportedModel item)
    {
        var outline = new StreamGeometry();
        using (var context = outline.Open())
        {
            Point At(int index) => new(item.Vertices[index].X, item.Vertices[index].Z);
            for (int i = 0; i < item.Lines.Length; i += 2)
            {
                context.BeginFigure(At(item.Lines[i]), false, false);
                context.LineTo(At(item.Lines[i + 1]), true, false);
            }
            for (int i = 0; i < item.Triangles.Length; i += 3)
            {
                context.BeginFigure(At(item.Triangles[i]), false, true);
                context.LineTo(At(item.Triangles[i + 1]), true, false);
                context.LineTo(At(item.Triangles[i + 2]), true, false);
            }
        }
        outline.Freeze();
        return outline;
    }

    private void AddElement(Model3DGroup scene, Element element, List<Element> floor, double y, bool active, string? overrideColor = null)
    {
        string color = overrideColor ?? (active && Selection.Contains(element) ? SelectedColor : ColorFor(element.Kind));
        var mesh = new MeshGeometry3D();
        Vector axis = element.End - element.Start;
        switch (element.Kind)
        {
            case Tool.Wall:
                foreach (var span in WallSpans(element, floor))
                {
                    Point start = element.Start + axis * span.From;
                    Point end = element.Start + axis * span.To;
                    if (element.TraceWindow && element.Height > 1.2)
                    {
                        double sill = Math.Min(.85, element.Height * .35);
                        double head = Math.Max(sill + .2, element.Height - .55);
                        AddBox(mesh, start, end, y, y + sill, element.Thickness);
                        AddBox(mesh, start, end, y + head, y + element.Height, element.Thickness);
                        AddMesh(scene, Box(start, end, y + sill, y + head, Math.Min(.045, element.Thickness)), "#97C9DD", active ? element : null);
                    }
                    else
                        AddBox(mesh, start, end, y, y + element.Height, element.Thickness);
                }
                break;
            case Tool.Door:
            case Tool.Exit:
                var wall = floor.FirstOrDefault(wall => Plan.ContainsOpening(wall, element));
                if (wall is not null && wall.Height > 2.1)
                    AddBox(mesh, element.Start, element.End, y + 2.1, y + wall.Height, wall.Thickness);
                AddBox(mesh, element.Start, element.End, y, y + .035, Math.Max(.3, wall?.Thickness ?? .19));
                break;
            case Tool.Window:
                var host = floor.FirstOrDefault(wall => Plan.FitsOpening(wall, element));
                double thickness = host?.Thickness ?? .19;
                double sillY = y + element.Sill;
                double topY = sillY + element.Height;
                if (sillY > y)
                    AddBox(mesh, element.Start, element.End, y, sillY, thickness);
                if (host is not null && topY < y + host.Height)
                    AddBox(mesh, element.Start, element.End, topY, y + host.Height, thickness);
                AddMesh(scene, mesh, WallColor, active ? element : null);
                AddMesh(scene, Box(element.Start, element.End, sillY, topY, Math.Min(.04, thickness)), color, active ? element : null);
                return;
            case Tool.Stair:
                const int steps = 15;
                for (int i = 0; i < steps; i++)
                {
                    double top = y + (i + 1) * Plan.LevelHeight / steps;
                    AddBox(mesh, element.Start + axis * ((double)i / steps), element.Start + axis * ((double)(i + 1) / steps),
                        top - .24, top, element.StairWidth);
                }
                break;
        }
        AddMesh(scene, mesh, color, active ? element : null);
    }

    private void AddMesh(Model3DGroup scene, MeshGeometry3D mesh, string color, Element? element = null)
    {
        if (mesh.Positions.Count == 0)
            return;
        var material = new DiffuseMaterial(BrushFor(color));
        var model = new GeometryModel3D(mesh, material);
        model.Freeze();
        scene.Children.Add(model);
        if (element is not null)
            sceneElements[model] = element;
    }

    private static MeshGeometry3D Box(Point from, Point to, double bottom, double top, double width)
    {
        var mesh = new MeshGeometry3D();
        AddBox(mesh, from, to, bottom, top, width);
        return mesh;
    }

    internal static void AddBox(MeshGeometry3D mesh, Point from, Point to, double bottom, double top, double width)
    {
        Vector axis = to - from;
        if (axis.Length < 1e-7)
            return;
        axis.Normalize();
        var side = new Vector(-axis.Y, axis.X) * (width / 2);
        Point[] corners = [from + side, to + side, to - side, from - side];
        int start = mesh.Positions.Count;
        foreach (double y in new[] { bottom, top })
            foreach (Point point in corners)
                mesh.Positions.Add(new Point3D(point.X, y, point.Y));
        int[] faces = [0, 2, 1, 0, 3, 2, 4, 5, 6, 4, 6, 7,
            0, 1, 5, 0, 5, 4, 1, 2, 6, 1, 6, 5,
            2, 3, 7, 2, 7, 6, 3, 0, 4, 3, 4, 7];
        foreach (int i in faces)
            mesh.TriangleIndices.Add(start + i);
    }

    private sealed class PlanDrawing(PlanCanvas editor) : FrameworkElement
    {
        protected override void OnRender(DrawingContext dc)
        {
            var minor = new Pen(BrushFor(GridColor), 1);
            var major = new Pen(BrushFor(MajorGridColor), 1);
            Point low = editor.Ground(new Point(0, 0));
            Point high = editor.Ground(new Point(ActualWidth, ActualHeight));
            double step = editor.Model.GridStep;
            while (step * editor.scale < 7)
                step *= 2;
            for (double i = Math.Ceiling(low.Y / step) * step; i <= high.Y; i += step)
            {
                Pen pen = i % 5 == 0 ? major : minor;
                dc.DrawLine(pen, editor.Screen(new Point(low.X, i)), editor.Screen(new Point(high.X, i)));
            }
            for (double i = Math.Ceiling(low.X / step) * step; i <= high.X; i += step)
            {
                Pen pen = i % 5 == 0 ? major : minor;
                dc.DrawLine(pen, editor.Screen(new Point(i, low.Y)), editor.Screen(new Point(i, high.Y)));
            }
            dc.DrawLine(new Pen(BrushFor(AxisX), 1), editor.Screen(new Point(low.X, 0)), editor.Screen(new Point(high.X, 0)));
            dc.DrawLine(new Pen(BrushFor(AxisZ), 1), editor.Screen(new Point(0, low.Y)), editor.Screen(new Point(0, high.Y)));
            Matrix transform = new(editor.scale, 0, 0, editor.scale, editor.Center.X, editor.Center.Y);
            dc.PushTransform(new MatrixTransform(transform));
            var referencePen = new Pen(BrushFor(ReferenceColor), 1 / editor.scale);
            foreach (var item in editor.Model.References.Where(item => item.Floor == editor.Floor)
                .Where(item => !ReferenceEquals(item, editor.DraftOriginal)).Concat(editor.DraftImage is { } draft ? [draft] : []))
            {
                if (item.ImagePng is not null)
                {
                    ModelVertex a = item.Vertices[0];
                    ModelVertex b = item.Vertices[1];
                    ModelVertex d = item.Vertices[3];
                    dc.PushTransform(new MatrixTransform(b.X - a.X, b.Z - a.Z, d.X - a.X, d.Z - a.Z, a.X, a.Z));
                    if (editor.TracedWalls.Length > 0) dc.PushOpacity(.52);
                    dc.DrawImage(Picture(item), new Rect(0, 0, 1, 1));
                    if (editor.TracedWalls.Length > 0) dc.Pop();
                    dc.Pop();
                    continue;
                }
                dc.DrawGeometry(null, referencePen, editor.outlines.GetValue(item, Outline));
            }
            dc.Pop();

            var floor = editor.Model.Floors[editor.Floor];
            foreach (var incoming in editor.Model.IncomingStairs(editor.Floor))
                DrawStair(dc, incoming, true, StairColor);
            foreach (var element in floor.OrderBy(item => item.Kind == Tool.Wall ? 0 : 1))
            {
                string color = editor.Selection.Contains(element) ? SelectedColor : ColorFor(element.Kind);
                var pen = new Pen(BrushFor(color), element.Kind == Tool.Wall ? Math.Max(2, element.Thickness * editor.scale) : 3);
                Point a = editor.Screen(element.Start);
                Point b = editor.Screen(element.End);
                Vector axis = b - a;
                switch (element.Kind)
                {
                    case Tool.Wall:
                        foreach (var span in WallSpans(element, floor))
                        {
                            Point start = a + axis * span.From;
                            Point end = a + axis * span.To;
                            if (element.TraceWindow)
                            {
                                dc.DrawLine(pen, start, end);
                                dc.DrawLine(new Pen(BrushFor("#B9E0F0"), Math.Max(1, pen.Thickness * .5)), start, end);
                            }
                            else
                                dc.DrawLine(pen, start, end);
                        }
                        break;
                    case Tool.Stair:
                        DrawStair(dc, element, false, color);
                        break;
                    case Tool.Window:
                        Vector side = new(-axis.Y, axis.X);
                        side *= 3 / side.Length;
                        dc.DrawLine(pen, a + side, b + side);
                        dc.DrawLine(pen, a - side, b - side);
                        break;
                    default:
                        pen.DashStyle = DashStyles.Dash;
                        dc.DrawLine(pen, a, b);
                        break;
                }
            }
            if (editor.Anchor is Point anchor)
                dc.DrawEllipse(BrushFor(SelectedColor), null, editor.Screen(anchor), 5, 5);
            if (editor.ArcThrough is Point through)
                dc.DrawEllipse(BrushFor(SelectedColor), null, editor.Screen(through), 4, 4);
            var previewPen = new Pen(BrushFor(SelectedColor), 3) { DashStyle = DashStyles.Dash };
            if (editor.ConstructionPreview is { } construction)
            {
                if (construction.Kind == Tool.Stair) DrawStair(dc, construction, false, SelectedColor);
                else dc.DrawLine(previewPen, editor.Screen(construction.Start), editor.Screen(construction.End));
            }
            foreach (var wall in editor.TracedWalls)
                dc.DrawLine(new Pen(BrushFor(wall.TraceWindow ? "#58ADCA" : "#087F83"), Math.Max(2, wall.Thickness * editor.scale)),
                    editor.Screen(wall.Start), editor.Screen(wall.End));
            foreach (var preview in editor.PreviewElements)
            {
                var pen = new Pen(previewPen.Brush, preview.Kind == Tool.Wall ? Math.Max(2, preview.Thickness * editor.scale) : 3)
                    { DashStyle = DashStyles.Dash };
                dc.DrawLine(pen, editor.Screen(preview.Start), editor.Screen(preview.End));
            }
            if ((editor.TransformPivot ?? (editor.WallAxis != Key.None ? editor.Anchor : null)) is Point pivot)
            {
                Key guide = editor.TransformPivot is null ? editor.WallAxis : editor.TransformAxis;
                Point at = editor.Screen(pivot);
                if (guide is Key.X or Key.Z)
                {
                    bool horizontal = guide == Key.X;
                    dc.DrawLine(new Pen(BrushFor(horizontal ? AxisX : AxisZ), 1),
                        horizontal ? new Point(0, at.Y) : new Point(at.X, 0),
                        horizontal ? new Point(ActualWidth, at.Y) : new Point(at.X, ActualHeight));
                }
                dc.DrawEllipse(BrushFor(SelectedColor), null, at, 4, 4);
            }
            Point[]? outline = editor.PreviewOutline;
            if (outline is null && editor.SelectedReference is { } selection)
                outline = [selection.Bounds.TopLeft, selection.Bounds.TopRight, selection.Bounds.BottomRight, selection.Bounds.BottomLeft];
            if (outline is not null)
                for (int i = 0; i < outline.Length; i++)
                    dc.DrawLine(previewPen, editor.Screen(outline[i]), editor.Screen(outline[(i + 1) % outline.Length]));
            Point origin = editor.Screen(new Point());
            var originInk = BrushFor(OriginColor);
            dc.DrawEllipse(Brushes.White, new Pen(originInk, 1.5), origin, 6, 6);
            dc.DrawEllipse(originInk, null, origin, 2.3, 2.3);
            var label = new FormattedText("(0, 0)", System.Globalization.CultureInfo.CurrentUICulture,
                FlowDirection.LeftToRight, new Typeface("Segoe UI"), 12, originInk, VisualTreeHelper.GetDpi(this).PixelsPerDip);
            dc.DrawText(label, origin + new Vector(9, -8));
        }

        private void DrawStair(DrawingContext dc, Element stair, bool incoming, string color)
        {
            Point a = editor.Screen(stair.Start);
            Point b = editor.Screen(stair.End);
            Vector axis = b - a;
            Vector along = axis / axis.Length;
            var side = new Vector(-along.Y, along.X);
            Vector width = side * (editor.scale * stair.StairWidth / 2);
            Brush ink = BrushFor(color);
            var edge = new Pen(ink, incoming ? 1.5 : 2);
            if (incoming) edge.DashStyle = DashStyles.Dash;
            dc.DrawLine(edge, a + width, b + width);
            dc.DrawLine(edge, a - width, b - width);
            for (int i = 0; i <= 12; i++)
            {
                Point tread = a + axis * (i / 12.0);
                dc.DrawLine(new Pen(ink, incoming ? .8 : 1.2), tread + width, tread - width);
            }
            Point tip = incoming ? a + axis * .25 : a + axis * .75;
            Vector arrow = along * (incoming ? -1 : 1);
            double head = Math.Min(9, axis.Length / 5);
            dc.DrawLine(edge, a + axis * .5, tip);
            dc.DrawLine(edge, tip, tip - arrow * head + side * head * .5);
            dc.DrawLine(edge, tip, tip - arrow * head - side * head * .5);
            dc.DrawEllipse(incoming ? ink : Brushes.White, new Pen(ink, 1.5), b, 4, 4);
            var text = new FormattedText(incoming ? "Вниз" : "Вверх", System.Globalization.CultureInfo.CurrentUICulture,
                FlowDirection.LeftToRight, new Typeface("Segoe UI"), 11, ink, VisualTreeHelper.GetDpi(this).PixelsPerDip);
            dc.DrawText(text, b + new Vector(6, -14));
        }
    }
}

using System.Windows;
using System.Windows.Input;
using System.Globalization;

namespace EvacPlan;

internal sealed partial class Editor
{
    private sealed record TransformMode(Key Kind, Point Start, Point Pivot, Element? Element, ImportedModel? Reference)
    {
        public Point Start { get; set; } = Start;
        public bool AwaitPointer { get; set; }
        public Key Axis { get; set; }
        public Point Current { get; set; } = Start;
        public Point Pointer { get; set; } = Start;
        public Element[] Group { get; init; } = [];
        public string Number { get; set; } = "";
    }

    private TransformMode? transform;
    private Point? arcThrough;
    private ImportedModel? selectedReference;

    private ImportedModel? ReferenceAt(Point point) => Plan.References.AsEnumerable().Reverse()
        .FirstOrDefault(item => item.Floor == canvas.Floor && item.Bounds.Contains(point));

    private void BeginTransform(Key kind)
    {
        CancelTransform();
        Element? element = canvas.Selected;
        if (element is null && selectedReference is null)
        {
            UpdateStatus("Сначала выберите объект или подложку.");
            return;
        }
        if (canvas.Selection.Count == 1 && element is not null && Plan.IsOpening(element.Kind) && kind != Key.G)
        {
            UpdateStatus("Проём следует за стеной. Клавиша G перемещает его вдоль стены.");
            return;
        }
        bool pointerReady = canvas.PointerOnFloor(out Point mouse);
        var bounds = selectedReference?.Bounds ?? Rect.Empty;
        var pivot = element is null ? bounds.TopLeft + (bounds.BottomRight - bounds.TopLeft) / 2
            : element.Start + (element.End - element.Start) / 2;
        var group = canvas.Selection.Count > 1 ? GroupForTransform() : [];
        if (canvas.Selection.Count > 1 && group.Length == 0)
        {
            UpdateStatus("Для группового преобразования выберите стены или лестницы. Проёмы следуют за стенами.");
            return;
        }
        if (group.Length > 0)
            pivot = CenterOf(group);
        transform = new TransformMode(kind, mouse, pivot, element, selectedReference)
        { AwaitPointer = !pointerReady, Group = group };
        canvas.TransformActive = true;
        if (pointerReady)
            PreviewTransform(mouse);
        else
        {
            UpdateTransformPreview(mouse);
            UpdateStatus("Наведите указатель на рабочую область, чтобы начать преобразование.");
        }
    }

    private void SetTransformAxis(Key key)
    {
        if (transform is { Kind: Key.G or Key.S } mode)
        {
            mode.Axis = mode.Axis == key ? Key.None : key;
            UpdateTransformPreview(mode.Pointer);
        }
    }

    private bool TransformKey(Key key)
    {
        if (transform is not { } mode)
            return false;
        if (key == Key.Escape) { CancelTransform(); return true; }
        if (Keyboard.Modifiers.HasFlag(ModifierKeys.Control))
            return false;
        if (key == Key.Enter) { FinishTransform(); return true; }
        if (key is Key.X or Key.Y or Key.Z) { SetTransformAxis(key == Key.Y ? Key.Z : key); return true; }
        if (key == Key.Back)
        {
            if (mode.Number.Length > 0) mode.Number = mode.Number[..^1];
        }
        else if (mode.Number.Length < 16)
        {
            char symbol = key switch
            {
                >= Key.D0 and <= Key.D9 => (char)('0' + (int)key - (int)Key.D0),
                >= Key.NumPad0 and <= Key.NumPad9 => (char)('0' + (int)key - (int)Key.NumPad0),
                Key.Decimal or Key.OemPeriod or Key.OemComma => '.',
                Key.OemMinus or Key.Subtract => '-',
                _ => '\0'
            };
            if (symbol == '\0') return false;
            if ((symbol != '-' || mode.Number.Length == 0) && (symbol != '.' || !mode.Number.Contains('.')))
                mode.Number += symbol;
        }
        UpdateTransformPreview(mode.Pointer);
        return true;
    }

    private static bool TryTransformNumber(TransformMode mode, out double value)
        => double.TryParse(mode.Number, NumberStyles.AllowLeadingSign | NumberStyles.AllowDecimalPoint,
            CultureInfo.InvariantCulture, out value) && double.IsFinite(value) && (mode.Kind != Key.S || value > 0);

    private static MatrixData Mapping(TransformMode mode)
    {
        Vector delta = mode.Current - mode.Start;
        double degrees = 0;
        double factor = 1;
        var initial = mode.Start - mode.Pivot;
        var latest = mode.Current - mode.Pivot;
        if (mode.Kind == Key.R)
        {
            degrees = initial.Length > .08 && latest.Length > .001 ? Vector.AngleBetween(initial, latest) : delta.X * 15;
            if (Keyboard.Modifiers.HasFlag(ModifierKeys.Shift))
                degrees = -NearestAngle(-degrees);
            delta = new Vector();
        }
        if (mode.Kind == Key.S)
        {
            factor = Math.Clamp(initial.Length > .08 ? latest.Length / initial.Length : Math.Exp(delta.X * .2), .01, 100);
            delta = new Vector();
        }
        if (mode.Axis == Key.X) delta.Y = 0;
        if (mode.Axis == Key.Z) delta.X = 0;
        if (TryTransformNumber(mode, out double exact))
        {
            if (mode.Kind == Key.G)
            {
                Vector direction = mode.Axis switch
                {
                    Key.X => new Vector(1, 0),
                    Key.Z => new Vector(0, -1),
                    _ => delta.Length > 1e-7 ? delta / delta.Length : new Vector(1, 0)
                };
                delta = direction * exact;
            }
            else if (mode.Kind == Key.R)
                degrees = -(exact % 360);
            else
                factor = exact;
        }
        var matrix = new System.Windows.Media.Matrix();
        matrix.ScaleAt(mode.Axis == Key.Z ? 1 : factor, mode.Axis == Key.X ? 1 : factor, mode.Pivot.X, mode.Pivot.Y);
        matrix.RotateAt(degrees, mode.Pivot.X, mode.Pivot.Y);
        matrix.Translate(delta.X, delta.Y);
        return new MatrixData(matrix, factor, delta, degrees);
    }

    private readonly record struct MatrixData(System.Windows.Media.Matrix Matrix, double Scale, Vector Delta, double Degrees);

    private void PreviewTransform(Point point)
    {
        if (transform is not { } mode)
            return;
        if (mode.AwaitPointer)
        {
            mode.Start = point;
            mode.AwaitPointer = false;
        }
        UpdateTransformPreview(point);
    }

    private void UpdateTransformPreview(Point point)
    {
        if (transform is not { } mode)
            return;
        mode.Pointer = point;
        mode.Current = point;
        if (mode.Kind == Key.G && mode.Axis == Key.None && Keyboard.Modifiers.HasFlag(ModifierKeys.Control))
        {
            Point anchor = mode.Group.Length == 0 && mode.Element is { } item
                ? ((item.Start - mode.Start).LengthSquared <= (item.End - mode.Start).LengthSquared ? item.Start : item.End)
                : mode.Pivot;
            Point target = anchor + (point - mode.Start);
            Point? nearest = Elements.Where(e => !canvas.Selection.Contains(e))
                .SelectMany(e => new[] { e.Start, e.End }).Append(new Point())
                .Where(endpoint => canvas.NearOnScreen(endpoint, target, 14))
                .OrderBy(endpoint => (endpoint - target).LengthSquared).Select(endpoint => (Point?)endpoint).FirstOrDefault();
            if (nearest is Point snap)
                mode.Current = mode.Start + (snap - anchor);
        }
        MatrixData map = Mapping(mode);
        Element[] selection = mode.Group.Length > 0 ? mode.Group : mode.Element is { } element ? [element] : [];
        canvas.PreviewElements = selection.Select(item => TransformedElement(item, map, mode)).OfType<Element>().ToArray();
        canvas.TransformPivot = mode.Pivot;
        canvas.TransformAxis = mode.Axis;
        if (mode.Reference is { } reference)
            canvas.PreviewOutline = new[] { reference.Bounds.TopLeft, reference.Bounds.TopRight,
                reference.Bounds.BottomRight, reference.Bounds.BottomLeft }.Select(map.Matrix.Transform).ToArray();
        canvas.Refresh();
        string value = mode.Kind switch
        {
            Key.G => $"Перемещение ΔX {map.Delta.X:0.###} м, ΔY {-map.Delta.Y:0.###} м",
            Key.R => $"Поворот {-map.Degrees:0.##}°",
            _ => $"Масштаб ×{map.Scale:0.###}"
        };
        string typed = mode.Number.Length > 0 ? $" · Ввод: {mode.Number}" : "";
        UpdateStatus($"{value}{typed} · X/Y — ось · Enter — применить, Esc — отменить");
    }

    private Element? TransformedElement(Element element, MatrixData map, TransformMode mode)
    {
        if (Plan.IsOpening(element.Kind))
        {
            var wall = Elements.FirstOrDefault(item => Plan.ContainsOpening(item, element));
            if (wall is null) return null;
            Vector axis = wall.End - wall.Start;
            double half = Math.Min(.5, (element.End - element.Start).Length / (2 * axis.Length));
            double at = Math.Clamp(Plan.Fraction(wall, map.Matrix.Transform(mode.Pivot)), half, 1 - half);
            return Plan.AtOpening(element, wall.Start + axis * (at - half), wall.Start + axis * (at + half));
        }
        double factor = mode.Axis == Key.None ? map.Scale : 1;
        return Plan.Segment(element.Kind, map.Matrix.Transform(element.Start), map.Matrix.Transform(element.End)) with
        {
            Height = element.Height * factor,
            Thickness = element.Thickness * factor,
            StairWidth = Math.Clamp(element.StairWidth * factor, .3, 8),
            TraceWindow = element.TraceWindow
        };
    }

    private void FinishTransform()
    {
        if (transform is not { } mode)
            return;
        if (mode.Number.Length > 0 && !TryTransformNumber(mode, out _))
        {
            UpdateStatus(mode.Kind == Key.S ? "Введите положительный коэффициент масштаба." : "Введите число.");
            return;
        }
        MatrixData map = Mapping(mode);
        Element[] previews = canvas.PreviewElements;
        CancelTransform();
        if (map.Matrix.IsIdentity && map.Scale == 1)
            return;
        try
        {
            if (mode.Group.Length > 0)
            {
                ApplyGroup(mode.Group, previews);
                return;
            }
            if (mode.Reference is { } item)
            {
                var updated = item with { Vertices = item.Vertices.Select(v =>
                {
                    Point at = map.Matrix.Transform(new Point(v.X, v.Z));
                    return new ModelVertex(at.X, mode.Axis == Key.None ? v.Y * map.Scale : v.Y, at.Y);
                }).ToArray() };
                if (!updated.IsValid(Plan.Floors.Count))
                    throw new System.IO.InvalidDataException("Подложка выходит за допустимый диапазон.");
                Remember();
                Plan.References[Plan.References.IndexOf(item)] = updated;
                selectedReference = updated;
            }
            else if (mode.Element is { } original && previews.FirstOrDefault() is { } replacement)
            {
                Vector axis = replacement.End - replacement.Start;
                if (axis.Length < Plan.MinLength || !Plan.Inside(replacement.Start) || !Plan.Inside(replacement.End))
                    throw new System.IO.InvalidDataException("Длина или координаты выходят за допустимые пределы.");
                if (original.Kind == Tool.Wall)
                {
                    if (!Plan.ValidWallSize(replacement.Height, replacement.Thickness))
                        throw new System.IO.InvalidDataException("Высота или толщина стены выходят за допустимые пределы.");
                    axis.Normalize();
                    ResizeWall(original, replacement, axis, scaleOpenings: true);
                    return;
                }
                if (Plan.IsOpening(original.Kind))
                {
                    var wall = Elements.FirstOrDefault(e => Plan.FitsOpening(e, original));
                    if (wall is null || !Plan.FitsOpening(wall, replacement))
                        throw new System.IO.InvalidDataException("Проём должен оставаться внутри стены.");
                    if (Elements.Any(other => !ReferenceEquals(other, original) && Plan.ContainsOpening(wall, other)
                        && Plan.OpeningsOverlap(wall, replacement, other)))
                        throw new System.IO.InvalidDataException("Проёмы пересекаются.");
                }
                Remember();
                Elements[Elements.FindIndex(e => ReferenceEquals(e, original))] = replacement;
                canvas.Selected = replacement;
            }
            Refresh();
        }
        catch (System.IO.InvalidDataException error) { UpdateStatus(error.Message); }
    }

    private void CancelTransform()
    {
        if (transform is null) return;
        transform = null;
        canvas.TransformActive = false;
        canvas.PreviewElements = [];
        canvas.PreviewOutline = null;
        canvas.TransformPivot = null;
        canvas.TransformAxis = Key.None;
        Refresh();
    }

    private void InsertArc(Point start, Point through, Point end)
    {
        Vector a = through - start;
        Vector b = end - start;
        double det = 2 * Vector.Determinant(a, b);
        if (Math.Abs(det) < 1e-8 * Math.Max(a.LengthSquared, b.LengthSquared))
        {
            UpdateStatus("Точки дуги должны лежать на разных прямых. Укажите другой конец.");
            return;
        }
        Point center = start + new Vector((a.LengthSquared * b.Y - b.LengthSquared * a.Y) / det,
            (b.LengthSquared * a.X - a.LengthSquared * b.X) / det);
        Vector radius = start - center;
        double initial = Math.Atan2(radius.Y, radius.X);
        static double From(double angle, double initial) => (angle - initial + 2 * Math.PI) % (2 * Math.PI);
        double middle = From(Math.Atan2(through.Y - center.Y, through.X - center.X), initial);
        double sweep = From(Math.Atan2(end.Y - center.Y, end.X - center.X), initial);
        if (middle > sweep) sweep -= 2 * Math.PI;
        int count = (int)Math.Clamp(Math.Max(Math.Ceiling(Math.Abs(sweep) * 18),
            Math.Ceiling(radius.Length * Math.Abs(sweep) / 2)), 2, 180);
        if (Elements.Count + count > 5000 || !double.IsFinite(radius.Length) || radius.Length * Math.Abs(sweep) < Plan.MinLength * count)
        {
            UpdateStatus("Дуга слишком короткая или превышен предел объектов на этаже.");
            return;
        }
        var arc = new List<Element>(count);
        double firstSweep = sweep < 0 ? middle - 2 * Math.PI : middle;
        int firstCount = Math.Clamp((int)Math.Round(count * firstSweep / sweep), 1, count - 1);
        Point before = start;
        for (int i = 1; i <= count; i++)
        {
            double offset = i <= firstCount ? firstSweep * i / firstCount
                : firstSweep + (sweep - firstSweep) * (i - firstCount) / (count - firstCount);
            double angle = initial + offset;
            Point after = i == count ? end : i == firstCount ? through
                : center + new Vector(Math.Cos(angle), Math.Sin(angle)) * radius.Length;
            if (!Plan.Inside(after) || (after - before).Length < Plan.MinLength)
            {
                UpdateStatus("Участки дуги слишком короткие или выходят за допустимые координаты.");
                return;
            }
            arc.Add(Plan.Segment(Tool.Wall, before, after));
            before = after;
        }
        Remember();
        Elements.AddRange(arc);
        canvas.Anchor = null;
        arcThrough = null;
        canvas.SetSelection(arc, arc[^1]);
        selectedReference = null;
        Refresh();
    }
}

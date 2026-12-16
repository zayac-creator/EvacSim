using System.IO;
using System.Text.Json;
using System.Windows;

namespace EvacPlan;

public enum Tool { Select, Wall, Door, Exit, Stair, Arc, Window }
public record Element(Tool Kind, double X, double Z, double ToX, double ToZ)
{
    public double Height { get; init; } = 2.8;
    public double Thickness { get; init; } = .19;
    public double StairWidth { get; init; } = 1.05;
    public bool TraceWindow { get; init; }
    public double Sill { get; init; } = .9;
    public Point Start => new(X, Z);
    public Point End => new(ToX, ToZ);
}

public sealed class Plan
{
    public const int DefaultGridRadius = 20;
    public const int MaxGridRadius = 500;
    public const double LevelHeight = 3;
    public const double OpeningWidth = 1;
    public const double MinLength = .001;
    public const int MaxFloors = 30;
    public List<List<Element>> Floors { get; set; } = [new()];
    public int GridRadius { get; set; } = DefaultGridRadius;
    public double GridStep { get; set; } = .5;
    public List<ImportedModel> References { get; set; } = [];

    public string Serialize() => JsonSerializer.Serialize(this, new JsonSerializerOptions { WriteIndented = true, IgnoreReadOnlyProperties = true });

    public static Plan Parse(string json)
    {
        var plan = JsonSerializer.Deserialize<Plan>(json);
        if (plan?.Floors is null || plan.Floors.Count is < 1 or > MaxFloors)
            throw new InvalidDataException("Некорректный список этажей.");
        if (plan.GridRadius is < 5 or > MaxGridRadius || plan.GridStep is not (>= .01 and <= 100) || plan.References is null
            || plan.References.Count > 30 || plan.References.Any(item => item is null || !item.IsValid(plan.Floors.Count)))
            throw new InvalidDataException("Некорректные параметры сетки или импортированных моделей.");
        for (int index = 0; index < plan.Floors.Count; index++)
        {
            var floor = plan.Floors[index];
            if (floor is null || floor.Count > 5000)
                throw new InvalidDataException("Некорректный список объектов.");
            foreach (var element in floor)
            {
                if (element is null || element.Kind is not (Tool.Wall or Tool.Door or Tool.Exit or Tool.Stair or Tool.Window)
                    || !plan.Inside(element.Start) || !plan.Inside(element.End)
                    || (element.End - element.Start).Length < MinLength)
                    throw new InvalidDataException("Некорректные координаты объекта.");
                if (element.Kind == Tool.Wall && !ValidWallSize(element.Height, element.Thickness))
                    throw new InvalidDataException("Некорректные размеры стены.");
                if (element.Kind == Tool.Stair && index == plan.Floors.Count - 1)
                    throw new InvalidDataException("Для лестницы требуется верхний этаж.");
                if (element.Kind == Tool.Stair && element.StairWidth is not (>= .3 and <= 8))
                    throw new InvalidDataException("Некорректная ширина лестницы.");
                if (IsOpening(element.Kind) && !floor.Any(wall => FitsOpening(wall, element)))
                    throw new InvalidDataException("Проём должен находиться внутри стены.");
            }
        }
        return plan;
    }

    public bool Inside(Point point) => Math.Abs(point.X) <= 100_000 && Math.Abs(point.Y) <= 100_000;
    public IEnumerable<Element> IncomingStairs(int floor) =>
        floor > 0 ? Floors[floor - 1].Where(e => e.Kind == Tool.Stair) : [];

    public static bool ValidWallSize(double height, double thickness) =>
        height is >= .1 and <= 30 && thickness is >= .02 and <= 3;

    public static double Fraction(Element element, Point point)
    {
        Vector axis = element.End - element.Start;
        return Vector.Multiply(point - element.Start, axis) / axis.LengthSquared;
    }

    public static double Distance(Element element, Point point)
        => (element.Start + (element.End - element.Start) * Math.Clamp(Fraction(element, point), 0, 1) - point).Length;

    public static bool ContainsOpening(Element wall, Element opening)
        => wall.Kind == Tool.Wall && IsOpening(opening.Kind)
            && Distance(wall, opening.Start) < 1e-6 && Distance(wall, opening.End) < 1e-6;

    public static bool IsOpening(Tool kind) => kind is Tool.Door or Tool.Exit or Tool.Window;

    public static bool FitsOpening(Element wall, Element opening) => ContainsOpening(wall, opening)
        && (opening.Kind == Tool.Window
            ? opening.Sill is >= 0 and <= 30 && opening.Height is >= .1 and <= 30
                && opening.Sill + opening.Height <= wall.Height + 1e-7
            : Math.Abs((opening.End - opening.Start).Length - OpeningWidth) < 1e-6);

    public static bool OpeningsOverlap(Element wall, Element a, Element b)
    {
        double aStart = Fraction(wall, a.Start), aEnd = Fraction(wall, a.End);
        double bStart = Fraction(wall, b.Start), bEnd = Fraction(wall, b.End);
        return Math.Min(Math.Max(aStart, aEnd), Math.Max(bStart, bEnd))
            - Math.Max(Math.Min(aStart, aEnd), Math.Min(bStart, bEnd)) > 1e-7;
    }

    public static Element AtOpening(Element opening, Point start, Point end)
        => opening with { X = start.X, Z = start.Y, ToX = end.X, ToZ = end.Y };

    public static Element Segment(Tool kind, Point start, Point end)
        => new(kind, start.X, start.Y, end.X, end.Y);
}

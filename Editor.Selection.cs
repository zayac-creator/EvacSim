using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;

namespace EvacPlan;

internal sealed partial class Editor
{
    private static readonly int[] angles = [0, 30, 45, 60, 90, 120, 135, 150, 180, 210, 225, 240, 270, 300, 315, 330];
    private static double PlanAngle(Vector axis) => Math.Atan2(-axis.Y, axis.X) * 180 / Math.PI;
    private static Vector AngleDirection(double angle)
    {
        double radians = angle * Math.PI / 180;
        return new Vector(Math.Cos(radians), -Math.Sin(radians));
    }
    private static int NearestAngle(double angle) => angles.MinBy(candidate => Math.Abs(Math.IEEERemainder(angle - candidate, 360)));

    private void ArmBox()
    {
        SetTool(Tool.Select);
        canvas.BoxArmed = true;
        UpdateStatus("Потяните рамку вокруг объектов. Shift добавляет их к выделению.");
    }

    private void SelectBox(Rect area, bool append)
    {
        var items = Elements.Where(item => TouchesBox(item, area)).ToArray();
        var selection = append ? canvas.Selection.Concat(items) : items;
        canvas.SetSelection(selection.Distinct((IEqualityComparer<Element>)ReferenceEqualityComparer.Instance),
            items.LastOrDefault() ?? (append ? canvas.Selected : null));
        selectedReference = null;
        Refresh();
    }

    private bool TouchesBox(Element item, Rect area)
    {
        if (!canvas.ScreenPoint(item.Start, 0, out Point start) || !canvas.ScreenPoint(item.End, 0, out Point end))
            return false;
        if (Intersects(start, end, area))
            return true;
        if (!canvas.Spatial || item.Kind is not (Tool.Wall or Tool.Stair))
            return false;
        double height = item.Kind == Tool.Wall ? item.Height : Plan.LevelHeight;
        if (!canvas.ScreenPoint(item.End, height, out Point topEnd))
            return false;
        if (item.Kind == Tool.Stair)
            return Intersects(start, topEnd, area);
        return canvas.ScreenPoint(item.Start, height, out Point topStart)
            && (Intersects(topStart, topEnd, area) || Intersects(start, topStart, area) || Intersects(end, topEnd, area)
                || InsideWall(area.TopLeft, [start, end, topEnd, topStart]));
    }

    private static bool InsideWall(Point point, Point[] corners)
    {
        double[] sides = Enumerable.Range(0, corners.Length).Select(index =>
            Vector.Determinant(corners[(index + 1) % corners.Length] - corners[index], point - corners[index])).ToArray();
        return sides.Any(side => Math.Abs(side) > 1e-7) && (sides.All(side => side >= 0) || sides.All(side => side <= 0));
    }

    private static bool Intersects(Point start, Point end, Rect area)
    {
        if (area.Contains(start) || area.Contains(end))
            return true;
        if (!new Rect(start, end).IntersectsWith(area))
            return false;
        Vector line = end - start;
        double side(Point p) => Vector.Determinant(line, p - start);
        return new[] { area.TopLeft, area.TopRight, area.BottomLeft, area.BottomRight }.Any(p => side(p) >= 0)
            && new[] { area.TopLeft, area.TopRight, area.BottomLeft, area.BottomRight }.Any(p => side(p) <= 0);
    }

    private Element[] GroupForTransform() => Elements.Where(e => canvas.Selection.Contains(e) && e.Kind is Tool.Wall or Tool.Stair).ToArray();
    private static Point CenterOf(IEnumerable<Element> items)
    {
        Point[] points = items.SelectMany(e => new[] { e.Start, e.End }).ToArray();
        return new Point((points.Min(p => p.X) + points.Max(p => p.X)) / 2,
            (points.Min(p => p.Y) + points.Max(p => p.Y)) / 2);
    }

    private void ApplyGroup(Element[] originals, Element[] replacements)
    {
        if (originals.Length != replacements.Length)
            throw new InvalidDataException("Не удалось преобразовать все выделенные объекты.");
        if (originals.SequenceEqual(replacements))
            return;
        var changes = new Dictionary<Element, Element>(ReferenceEqualityComparer.Instance);
        foreach (var (before, after) in originals.Zip(replacements))
        {
            if (!Plan.Inside(after.Start) || !Plan.Inside(after.End) || (after.End - after.Start).Length < Plan.MinLength
                || after.Kind == Tool.Wall && !Plan.ValidWallSize(after.Height, after.Thickness))
                throw new InvalidDataException("Группа выходит за допустимые координаты или размеры.");
            changes.Add(before, after);
        }
        foreach (var opening in Elements.Where(e => Plan.IsOpening(e.Kind)))
        {
            var oldWall = originals.FirstOrDefault(wall => Plan.ContainsOpening(wall, opening));
            if (oldWall is null)
                continue;
            Element wallAfter = changes[oldWall];
            if (Plan.ContainsOpening(wallAfter, opening) && oldWall.Start == wallAfter.Start && oldWall.End == wallAfter.End)
                continue;
            Vector axis = wallAfter.End - wallAfter.Start;
            double middle = Plan.Fraction(oldWall, opening.Start + (opening.End - opening.Start) / 2);
            double half = (opening.End - opening.Start).Length / (2 * axis.Length);
            if (middle - half < -1e-8 || middle + half > 1 + 1e-8)
                throw new InvalidDataException("После преобразования проём выйдет за пределы стены.");
            var updated = Plan.AtOpening(opening, wallAfter.Start + axis * (middle - half), wallAfter.Start + axis * (middle + half));
            if (!Plan.FitsOpening(wallAfter, updated))
                throw new InvalidDataException("После преобразования окно выйдет за пределы стены.");
            changes.Add(opening, updated);
        }
        var result = Elements.Select(e => changes.GetValueOrDefault(e, e)).ToList();
        foreach (var wall in replacements.Where(e => e.Kind == Tool.Wall))
        {
            var openings = result.Where(e => Plan.ContainsOpening(wall, e)).ToArray();
            if (openings.Any(e => !Plan.FitsOpening(wall, e)) || HasOverlappingOpenings(wall, openings))
                throw new InvalidDataException("После преобразования проёмы пересекаются.");
        }
        Remember();
        Plan.Floors[canvas.Floor] = result;
        Element[] selection = canvas.Selection.Select(e => changes.GetValueOrDefault(e, e)).ToArray();
        Element? active = canvas.Selected is { } current ? changes.GetValueOrDefault(current, current) : null;
        canvas.SetSelection(selection, active);
        Refresh();
    }

    private void EditThickness()
    {
        CancelTransform();
        var walls = Elements.Where(e => e.Kind == Tool.Wall && canvas.Selection.Contains(e)).ToArray();
        if (walls.Length == 0)
        {
            UpdateStatus("Выберите одну или несколько стен.");
            return;
        }
        var form = new Options(this, "Толщина стен");
        var field = form.Number("Толщина, м (0,02–3)", walls[^1].Thickness);
        form.Apply("Применить", () =>
        {
            double thickness = ReadNumber(field);
            if (thickness is < .02 or > 3)
                throw new InvalidDataException("Введите толщину от 0,02 до 3 м.");
            ApplyGroup(walls, walls.Select(wall => wall with { Thickness = thickness }).ToArray());
        });
        form.ShowDialog();
    }

    private void Align()
    {
        CancelTransform();
        Element[] items = GroupForTransform();
        if (items.Length == 0)
        {
            UpdateStatus("Выберите стену или лестницу, чтобы выровнять.");
            return;
        }
        Element active = canvas.Selected is { Kind: Tool.Wall or Tool.Stair } element ? element : items[^1];
        var form = new Options(this, "Выровнять");
        string[] choices = ["Поместить центр на ось X (Y = 0)", "Поместить центр на ось Y (X = 0)",
            .. angles.Select(angle => angle switch
            {
                0 or 180 => $"{angle}° · параллельно X",
                90 or 270 => $"{angle}° · параллельно Y",
                _ => $"{angle}°"
            })];
        form.Body.Children.Add(new TextBlock { Text = "Ось или направление активного объекта" });
        var target = new ComboBox { ItemsSource = choices, SelectedIndex = 2, Margin = new Thickness(0, 6, 0, 6) };
        form.Body.Children.Add(target);
        form.Apply("Выровнять", () =>
        {
            Point pivot = CenterOf(items);
            var matrix = new System.Windows.Media.Matrix();
            if (target.SelectedIndex == 0) matrix.Translate(0, -pivot.Y);
            else if (target.SelectedIndex == 1) matrix.Translate(-pivot.X, 0);
            else matrix.RotateAt(PlanAngle(active.End - active.Start) - angles[target.SelectedIndex - 2], pivot.X, pivot.Y);
            ApplyGroup(items, items.Select(item =>
            {
                Point from = matrix.Transform(item.Start);
                Point to = matrix.Transform(item.End);
                return item with { X = from.X, Z = from.Y, ToX = to.X, ToZ = to.Y };
            }).ToArray());
        });
        form.ShowDialog();
    }
}

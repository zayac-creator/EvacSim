using System.IO;
using System.Windows;

namespace EvacPlan;

internal sealed partial class Editor
{
    private double windowWidth = 1.2;
    private double windowHeight = 1.25;
    private double windowSill = .9;

    private void WindowOptions()
    {
        CancelTransform();
        Element? selected = canvas.Selection.Count == 1 && canvas.Selected is { Kind: Tool.Window } window ? window : null;
        var form = new Options(this, selected is null ? "Размеры нового окна" : "Размеры окна");
        var width = form.Number("Ширина, м", selected is null ? windowWidth : (selected.End - selected.Start).Length);
        var height = form.Number("Высота, м", selected?.Height ?? windowHeight);
        var sill = form.Number("От пола до нижнего края, м", selected?.Sill ?? windowSill);
        form.Apply("Применить", () =>
        {
            double w = ReadNumber(width), h = ReadNumber(height), s = ReadNumber(sill);
            if (w is < .1 or > 30 || h is < .1 or > 30 || s < 0 || h + s > 30)
                throw new InvalidDataException("Ширина и высота от 0,1 до 30 м. Нижний край от пола, верхний не выше 30 м.");
            if (selected is null)
            {
                (windowWidth, windowHeight, windowSill) = (w, h, s);
                SetTool(Tool.Window);
                return;
            }
            var wall = Elements.FirstOrDefault(e => Plan.FitsOpening(e, selected))
                ?? throw new InvalidDataException("Стена окна не найдена.");
            Vector axis = wall.End - wall.Start;
            double at = Plan.Fraction(wall, selected.Start + (selected.End - selected.Start) / 2);
            double half = w / (2 * axis.Length);
            var updated = Plan.AtOpening(selected, wall.Start + axis * (at - half), wall.Start + axis * (at + half))
                with { Height = h, Sill = s };
            if (!Plan.FitsOpening(wall, updated))
                throw new InvalidDataException("Окно выходит за границы стены.");
            if (Elements.Any(e => !ReferenceEquals(e, selected) && Plan.ContainsOpening(wall, e)
                && Plan.OpeningsOverlap(wall, updated, e)))
                throw new InvalidDataException("Окно пересекается с другим проёмом.");
            Remember();
            Elements[Elements.FindIndex(e => ReferenceEquals(e, selected))] = updated;
            canvas.Selected = updated;
            Refresh();
        });
        form.ShowDialog();
    }
}

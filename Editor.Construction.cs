using Microsoft.Win32;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;

namespace EvacPlan;

internal sealed partial class Editor
{
    private bool chainWalls = true;
    private double stairWidth = 1.05;
    private sealed record TraceDraft(ImportedModel? Original, ImportedModel Image, Element[] Walls);
    private TraceDraft? trace;
    private readonly Button traceAccept;
    private readonly Button traceCancel;

    private void PreviewConstruction(Point position)
    {
        if (canvas.Anchor is not Point start || canvas.ActiveTool is not (Tool.Wall or Tool.Stair))
            return;
        Point end = SnapConstruction(position);
        double length = (end - start).Length;
        if (length < Plan.MinLength || !Plan.Inside(end))
        {
            if (canvas.ConstructionPreview is null) return;
            canvas.ConstructionPreview = null;
            canvas.Refresh();
            UpdateStatus();
            return;
        }
        canvas.ConstructionPreview = Plan.Segment(canvas.ActiveTool, start, end) with { StairWidth = stairWidth };
        canvas.Refresh();
        string message = canvas.ActiveTool == Tool.Stair
            ? $"Марш {length:0.##} м · ширина {stairWidth:0.##} м · этаж {canvas.Floor + 1} → {canvas.Floor + 2}"
            : $"Стена {length:0.##} м · {PlanAngle(end - start):0.#}° · ЛКМ — поставить, Enter / Esc — завершить";
        UpdateStatus(message);
    }

    private bool EndConstruction()
    {
        if (canvas.Anchor is null)
            return false;
        canvas.Anchor = null;
        arcThrough = null;
        canvas.ConstructionPreview = null;
        Refresh();
        return true;
    }

    private void StairOptions()
    {
        CancelTransform();
        Element? stair = canvas.Selected is { Kind: Tool.Stair } selected && canvas.Selection.Count == 1 ? selected : null;
        var form = new Options(this, stair is null ? "Ширина новой лестницы" : "Ширина лестницы");
        var field = form.Number("Ширина марша, м (0,3–8)", stair?.StairWidth ?? stairWidth);
        form.Apply("Применить", () =>
        {
            double width = ReadNumber(field);
            if (width is < .3 or > 8)
                throw new InvalidDataException("Введите ширину от 0,3 до 8 м.");
            stairWidth = width;
            if (stair is not null)
                ApplyGroup([stair], [stair with { StairWidth = width }]);
        });
        form.ShowDialog();
    }

    private void TraceImage()
    {
        CancelTransform();
        CancelTrace();
        EndConstruction();
        ImportedModel? original = selectedReference is { ImagePng: not null } reference && reference.Floor == canvas.Floor
            ? reference : null;
        string? path = null;
        if (original is null)
        {
            var picker = new OpenFileDialog { Filter = "План этажа (изображение)|*.png;*.jpg;*.jpeg;*.tif;*.tiff;*.bmp;*.tga;*.webp" };
            if (picker.ShowDialog(this) != true)
                return;
            path = picker.FileName;
        }
        int floor = canvas.Floor;
        static Vector Edge(ImportedModel image) => new(image.Vertices[1].X - image.Vertices[0].X, image.Vertices[1].Z - image.Vertices[0].Z);
        var form = new Options(this, "Стены из картинки");
        form.Body.Children.Add(new TextBlock
        {
            Text = "Для чёткого плана с тёмными горизонтальными и вертикальными стенами. Ширина относится ко всему изображению.",
            TextWrapping = TextWrapping.Wrap
        });
        var widthField = form.Number("Ширина всего изображения, м", original is null ? 20 : Edge(original).Length);
        var minField = form.Number("Минимальная длина стены, м", .35);
        var contrast = form.Number("Порог темноты (0–255)", 120);
        var stroke = form.Number("Минимальная толщина линии, пиксели", 4);
        var windows = new CheckBox { Content = "Искать оконные линии по внешнему контуру", IsChecked = true, Margin = new Thickness(0, 8, 0, 0) };
        form.Body.Children.Add(windows);
        form.ApplyAsync("Показать результат", async () =>
        {
            double width = ReadNumber(widthField);
            double minimum = ReadNumber(minField);
            double threshold = ReadNumber(contrast);
            double minimumStroke = ReadNumber(stroke);
            bool includeWindows = windows.IsChecked == true;
            if (width is < .1 or > 1000 || minimum < Plan.MinLength || threshold is < 0 or > 255
                || threshold != Math.Truncate(threshold) || minimumStroke is < 1 or > 30 || minimumStroke != Math.Truncate(minimumStroke))
                throw new InvalidDataException("Ширина 0,1–1000 м, длина от 0,001 м, порог 0–255 и толщина 1–30 пикселей.");
            var result = await Task.Run(() =>
            {
                var source = original ?? ReferenceFiles.Read(path!, floor, .01, false, 0, 0,
                    null, ReferenceFiles.FindExecutable("magick.exe"), null, 1);
                ModelVertex origin = source.Vertices[0];
                double current = Edge(source).Length;
                if (current <= 0) throw new InvalidDataException("У подложки нулевая ширина.");
                double factor = width / current;
                var image = Math.Abs(factor - 1) < 1e-9 ? source : source with
                {
                    Vertices = source.Vertices.Select(v => new ModelVertex(origin.X + (v.X - origin.X) * factor, v.Y,
                        origin.Z + (v.Z - origin.Z) * factor)).ToArray()
                };
                image = image with { PlanOnly = true };
                return new TraceDraft(original, image, FloorImageTrace.Extract(image, minimum, (int)threshold, (int)minimumStroke, includeWindows));
            });
            if (result.Walls.Length == 0)
                throw new InvalidDataException("Стены не найдены. Попробуйте увеличить порог или уменьшить минимальную длину и толщину.");
            SetView(false);
            SetTool(Tool.Select);
            trace = result;
            canvas.Selected = null;
            selectedReference = null;
            canvas.DraftImage = result.Image;
            canvas.DraftOriginal = result.Original;
            canvas.TracedWalls = result.Walls;
            traceAccept.Visibility = traceCancel.Visibility = Visibility.Visible;
            canvas.Fit(result.Image);
            Refresh();
        });
        form.ShowDialog();
    }

    private void AcceptTrace()
    {
        if (trace is not { } draft)
            return;
        Element[] walls = draft.Walls.Where(w => Plan.Inside(w.Start) && Plan.Inside(w.End)
            && !Elements.Any(existing => existing.Kind == Tool.Wall
                && Plan.Distance(existing, w.Start) <= .025 && Plan.Distance(existing, w.End) <= .025)).ToArray();
        if (Elements.Count + walls.Length > 5000 || draft.Original is null && Plan.References.Count >= 30)
        {
            UpdateStatus("В проекте достигнут предел стен или подложек.");
            return;
        }
        Remember();
        Elements.AddRange(walls);
        if (draft.Original is null) Plan.References.Add(draft.Image);
        else Plan.References[Plan.References.IndexOf(draft.Original)] = draft.Image;
        CancelTrace();
        canvas.SetSelection(walls, walls.LastOrDefault());
        Refresh();
        int windowCount = walls.Count(wall => wall.TraceWindow);
        UpdateStatus($"Стены: {walls.Length - windowCount} · Оконные участки: {windowCount} · Двери и лестницы добавляются вручную.");
    }

    private void CancelTrace()
    {
        if (trace is null)
            return;
        trace = null;
        canvas.TracedWalls = [];
        canvas.DraftImage = null;
        canvas.DraftOriginal = null;
        traceAccept.Visibility = traceCancel.Visibility = Visibility.Collapsed;
        Refresh();
    }
}

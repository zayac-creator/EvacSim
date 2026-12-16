using Microsoft.Win32;
using System.Globalization;
using System.IO;
using System.Windows;
using System.Windows.Controls;

namespace EvacPlan;

internal sealed partial class Editor
{
    private void EditGrid()
    {
        var form = new Options(this, "Шаг сетки");
        var radius = form.Number("Базовый шаг, м (0,01–100)", Plan.GridStep);
        form.Apply("Применить", () =>
        {
            double value = ReadNumber(radius);
            if (value is < .01 or > 100)
                throw new InvalidDataException("Введите шаг от 0,01 до 100 м.");
            if (Plan.GridStep != value)
            {
                Remember();
                Plan.GridStep = value;
                Refresh();
            }
        });
        form.ShowDialog();
    }

    private void EditWall(bool create)
    {
        CancelTransform();
        Element? original = !create && canvas.Selected is { Kind: Tool.Wall } wall ? wall : null;
        if (!create && original is null)
        {
            UpdateStatus("Выберите стену на плане или в 3D.");
            return;
        }
        Point start = original?.Start ?? canvas.Anchor ?? new Point();
        Vector axis = original is null ? new Vector(4, 0) : original.End - original.Start;
        var form = new Options(this, original is null ? "Новая стена" : "Размеры стены");
        var x = form.Number("Начало X, м", start.X);
        var z = form.Number("Начало Z, м", start.Y);
        var length = form.Number("Длина, м", axis.Length);
        var angle = form.Number("Угол от оси +X к +Z, °", Math.Atan2(axis.Y, axis.X) * 180 / Math.PI);
        var height = form.Number("Высота, м", original?.Height ?? 2.8);
        var thickness = form.Number("Толщина, м", original?.Thickness ?? .19);
        form.Apply(original is null ? "Создать" : "Сохранить размеры", () =>
        {
            double meters = ReadNumber(length);
            double facing = (ReadNumber(angle) % 360) * Math.PI / 180;
            Point from = new(ReadNumber(x), ReadNumber(z));
            Vector direction = new(Math.Cos(facing), Math.Sin(facing));
            Point to = from + direction * meters;
            var size = Plan.Segment(Tool.Wall, from, to) with
            { Height = ReadNumber(height), Thickness = ReadNumber(thickness), TraceWindow = original?.TraceWindow == true };
            if (meters < Plan.MinLength || !Plan.ValidWallSize(size.Height, size.Thickness))
                throw new InvalidDataException("Длина от 0,001 м, высота 0,1–30 м, толщина 0,02–3 м.");
            if (!Plan.Inside(from) || !Plan.Inside(to))
                throw new InvalidDataException("Координаты стены должны быть в пределах ±100 000 м.");
            if (original is null)
            {
                if (Elements.Count >= 5000)
                    throw new InvalidDataException("Достигнут предел объектов на этаже.");
                Insert(size);
                return;
            }
            ResizeWall(original, size, direction);
        });
        form.ShowDialog();
    }

    private void ResizeWall(Element original, Element replacement, Vector direction, bool scaleOpenings = false)
    {
        double oldLength = (original.End - original.Start).Length;
        double newLength = (replacement.End - replacement.Start).Length;
        var moved = new List<(int Index, Element Opening)>();
        for (int i = 0; i < Elements.Count; i++)
        {
            Element opening = Elements[i];
            if (!Plan.ContainsOpening(original, opening))
                continue;
            double a = Math.Clamp(Plan.Fraction(original, opening.Start), 0, 1) * oldLength;
            double b = Math.Clamp(Plan.Fraction(original, opening.End), 0, 1) * oldLength;
            if (scaleOpenings)
            {
                double center = (a + b) / 2 * newLength / oldLength;
                double halfWidth = (opening.End - opening.Start).Length / 2;
                a = center - halfWidth;
                b = center + halfWidth;
            }
            if (Math.Min(a, b) < -1e-7 || Math.Max(a, b) > newLength + 1e-7)
                throw new InvalidDataException("После укорачивания стены проём окажется за её пределами.");
            var updated = Plan.AtOpening(opening, replacement.Start + direction * a, replacement.Start + direction * b);
            if (!Plan.FitsOpening(replacement, updated))
                throw new InvalidDataException("После изменения стены окно выходит за её пределы.");
            moved.Add((i, updated));
        }
        if (HasOverlappingOpenings(replacement, moved.Select(pair => pair.Opening)))
            throw new InvalidDataException("После изменения размеров проёмы пересекутся.");
        Remember();
        int wallIndex = Elements.FindIndex(item => ReferenceEquals(item, original));
        Elements[wallIndex] = replacement;
        foreach (var (index, opening) in moved)
            Elements[index] = opening;
        canvas.Anchor = null;
        canvas.Selected = replacement;
        Refresh();
    }

    private static bool HasOverlappingOpenings(Element wall, IEnumerable<Element> openings)
    {
        var sorted = openings.OrderBy(e => Math.Min(Plan.Fraction(wall, e.Start), Plan.Fraction(wall, e.End))).ToArray();
        return sorted.Zip(sorted.Skip(1)).Any(pair => Plan.OpeningsOverlap(wall, pair.First, pair.Second));
    }

    private void Import()
    {
        CancelTransform();
        if (Plan.References.Count >= 30)
        {
            UpdateStatus("В проект можно добавить до 30 подложек.");
            return;
        }
        var dialog = new OpenFileDialog { Filter = ReferenceFiles.Filter };
        if (dialog.ShowDialog(this) != true)
            return;
        string extension = Path.GetExtension(dialog.FileName).ToLowerInvariant();
        var form = new Options(this, $"Импорт на этаж {canvas.Floor + 1}");
        form.Body.Children.Add(new TextBlock { Text = Path.GetFileName(dialog.FileName), TextWrapping = TextWrapping.Wrap });
        bool geometry = ReferenceFiles.IsGeometry(extension);
        var units = form.Number(geometry ? "Метров в одной единице файла (1 м = 1, 1 мм = 0,001)" : "Метров на пиксель изображения",
            extension is ".obj" or ".blend" ? 1 : geometry ? .001 : .01);
        var x = form.Number("Смещение по X, м", 0);
        var z = form.Number("Смещение по Z, м", 0);
        var zUp = new CheckBox { Content = "Вертикальная ось в файле — Z", IsChecked = extension != ".obj", Margin = new Thickness(0, 8, 0, 4) };
        if (extension is ".obj" or ".stl")
            form.Body.Children.Add(zUp);
        TextBox? pageField = extension == ".pdf" ? form.Number("Страница PDF", 1) : null;
        string? blender = extension == ".blend" ? ReferenceFiles.FindExecutable("blender.exe") : null;
        string? magick = geometry ? null : ReferenceFiles.FindExecutable("magick.exe");
        string? poppler = extension == ".pdf" ? ReferenceFiles.FindExecutable("pdftoppm.exe") : null;
        void ConverterPicker(string executable, Action<string> select)
        {
            var bar = new WrapPanel();
            form.Body.Children.Add(bar);
            Button? choice = null;
            choice = Add(bar, $"Указать {executable}…", () =>
            {
                var picker = new OpenFileDialog { Filter = $"{executable}|{executable}", FileName = executable };
                if (picker.ShowDialog(form) == true)
                {
                    select(picker.FileName);
                    choice!.Content = $"{executable} выбран";
                }
            });
        }
        if (extension == ".blend" && blender is null)
            ConverterPicker("blender.exe", path => blender = path);
        if (!geometry && magick is null && extension is not (".png" or ".jpg" or ".jpeg" or ".bmp" or ".tga" or ".tif" or ".tiff"))
            ConverterPicker("magick.exe", path => magick = path);
        if (extension == ".pdf" && poppler is null)
            ConverterPicker("pdftoppm.exe", path => poppler = path);
        form.ApplyAsync("Импортировать", async () =>
        {
            double scale = ReadNumber(units);
            if (scale <= 0)
                throw new InvalidDataException("Масштаб должен быть больше нуля.");
            double page = pageField is null ? 1 : ReadNumber(pageField);
            if (page < 1 || page > 100_000 || page != Math.Truncate(page))
                throw new InvalidDataException("Введите целый положительный номер страницы.");
            int floor = canvas.Floor;
            bool vertical = zUp.IsChecked == true;
            double dx = ReadNumber(x);
            double dz = ReadNumber(z);
            var item = await Task.Run(() => ReferenceFiles.Read(dialog.FileName, floor, scale, vertical, dx, dz,
                blender, magick, poppler, (int)page));
            Remember();
            Plan.References.Add(item);
            canvas.Selected = null;
            selectedReference = item;
            canvas.Fit(item);
            SetTool(Tool.Select);
            UpdateStatus($"Добавлена подложка «{item.Name}»");
        });
        form.ShowDialog();
    }

    private void ManageReferences()
    {
        CancelTransform();
        if (Plan.References.Count == 0)
        {
            UpdateStatus("В проекте пока нет импортированных подложек.");
            return;
        }
        var form = new Options(this, "Импортированные подложки");
        var items = new ComboBox
        {
            ItemsSource = Plan.References.Select(item => $"Этаж {item.Floor + 1} · {item.Name}").ToArray(),
            SelectedIndex = Math.Max(0, Plan.References.FindIndex(item => item.Floor == canvas.Floor)),
            Margin = new Thickness(0, 5, 0, 5)
        };
        form.Body.Children.Add(items);
        var actions = new WrapPanel { HorizontalAlignment = HorizontalAlignment.Right };
        form.Body.Children.Add(actions);
        Add(actions, "Показать", () =>
        {
            ImportedModel item = Plan.References[items.SelectedIndex];
            SetFloor(item.Floor);
            SyncFloors();
            canvas.Fit(item);
            selectedReference = item;
            SetTool(Tool.Select);
            form.Close();
        });
        Add(actions, "Удалить подложку", () =>
        {
            Remember();
            var item = Plan.References[items.SelectedIndex];
            Plan.References.RemoveAt(items.SelectedIndex);
            if (ReferenceEquals(selectedReference, item)) selectedReference = null;
            Refresh();
            form.Close();
        });
        form.ShowDialog();
    }

    private static double ReadNumber(TextBox field)
    {
        if (double.TryParse(field.Text.Trim().Replace(',', '.'), NumberStyles.Float, CultureInfo.InvariantCulture, out double value)
            && double.IsFinite(value))
            return value;
        field.Focus();
        throw new InvalidDataException("Введите число.");
    }

    private sealed class Options : Window
    {
        public StackPanel Body { get; } = new() { Margin = new Thickness(18) };

        public Options(Window owner, string title)
        {
            Owner = owner;
            Title = title;
            FontFamily = owner.FontFamily;
            FontSize = owner.FontSize;
            WindowStartupLocation = WindowStartupLocation.CenterOwner;
            Width = 440;
            SizeToContent = SizeToContent.Height;
            ResizeMode = ResizeMode.NoResize;
            ShowInTaskbar = false;
            Content = Body;
        }

        public TextBox Number(string label, double initial)
        {
            Body.Children.Add(new TextBlock { Text = label, Margin = new Thickness(0, 5, 0, 2) });
            var field = new TextBox { Text = initial.ToString("G15", CultureInfo.CurrentCulture), Padding = new Thickness(5, 3, 5, 3) };
            Body.Children.Add(field);
            return field;
        }

        public void Apply(string title, Action apply) => ApplyAsync(title, () =>
        {
            apply();
            return Task.CompletedTask;
        });

        public void ApplyAsync(string title, Func<Task> apply)
        {
            var error = new TextBlock { TextWrapping = TextWrapping.Wrap, Foreground = PlanCanvas.BrushFor("#AA2756"), Margin = new Thickness(0, 7, 0, 3) };
            Body.Children.Add(error);
            var actions = new WrapPanel { HorizontalAlignment = HorizontalAlignment.Right };
            Body.Children.Add(actions);
            bool busy = false;
            Closing += (_, e) => e.Cancel = busy;
            Add(actions, title, async () =>
            {
                if (busy) return;
                try
                {
                    busy = true;
                    Body.IsEnabled = false;
                    error.Text = "";
                    await apply();
                    busy = false;
                    DialogResult = true;
                }
                catch (Exception exception) when (exception is IOException or InvalidDataException or UnauthorizedAccessException
                    or FormatException or NotSupportedException or System.Xml.XmlException or System.ComponentModel.Win32Exception
                    or System.Runtime.InteropServices.COMException or ArgumentException)
                {
                    error.Text = exception.Message;
                }
                finally
                {
                    busy = false;
                    Body.IsEnabled = true;
                }
            }).IsDefault = true;
            Add(actions, "Отмена", () => Close()).IsCancel = true;
        }
    }
}

using Microsoft.Win32;
using System.IO;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;

namespace EvacPlan;

internal sealed partial class Editor : Window
{
    private readonly PlanCanvas canvas = new();
    private readonly ComboBox floorPicker = new() { Width = 115, Margin = new Thickness(4) };
    private readonly TextBlock status = new() { Margin = new Thickness(14, 9, 14, 9), TextWrapping = TextWrapping.Wrap };
    private readonly Dictionary<Tool, Button> tools = new();
    private record Snapshot(Plan Model, int Floor, object Revision);
    private readonly Stack<Snapshot> undo = new();
    private readonly Stack<Snapshot> redo = new();
    private string? path;
    private object revision = new();
    private object saved;
    private bool syncingFloors;
    private Plan Plan => canvas.Model;
    private List<Element> Elements => Plan.Floors[canvas.Floor];

    [STAThread]
    private static void Main(string[] args)
    {
        if (args is ["--self-test"])
        {
            SmokeTest.Run();
            return;
        }
        if (args is ["--trace-test", string image])
        {
            SmokeTest.TraceFile(image);
            return;
        }
        var editor = new Editor();
        if (args is ["--hose-example"])
            editor.Loaded += (_, _) => editor.ShowHoseExample();
        new Application().Run(editor);
    }

    public Editor()
    {
        Width = 1140;
        Height = 780;
        MinWidth = 720;
        MinHeight = 430;
        WindowStartupLocation = WindowStartupLocation.CenterScreen;
        FontFamily = new FontFamily("Segoe UI");
        FontSize = 14;
        Background = PlanCanvas.BrushFor("#EAF0F6");
        saved = revision;

        var layout = new DockPanel();
        Content = layout;
        var fileBar = Toolbar(layout);
        Add(fileBar, "Новый", New);
        Add(fileBar, "Открыть…", Open);
        Add(fileBar, "Сохранить", () => Save());
        Add(fileBar, "Сохранить как…", () => Save(true));
        Add(fileBar, "Отменить", () => Restore(undo, redo));
        Add(fileBar, "Повторить", () => Restore(redo, undo));
        Add(fileBar, "Импорт…", Import);
        Add(fileBar, "Подложки…", ManageReferences);
        var floorBar = Toolbar(layout);
        floorBar.Children.Add(floorPicker);
        Add(floorBar, "+ Этаж", AddFloor);
        Add(floorBar, "2D", () => SetView(false));
        Add(floorBar, "3D", () => SetView(true));
        var overview = new CheckBox { Content = "Все этажи в 3D", VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(12, 4, 4, 4) };
        overview.Checked += (_, _) => SetOverview(true);
        overview.Unchecked += (_, _) => SetOverview(false);
        floorBar.Children.Add(overview);
        Add(floorBar, "Сбросить вид", canvas.ResetView);
        Add(floorBar, "Шаг сетки…", EditGrid);
        Add(floorBar, "Пример пожарного крана", ShowHoseExample);

        var toolBar = Toolbar(layout);
        foreach (var (tool, label) in new[] { (Tool.Select, "Выбор"), (Tool.Wall, "Стена"), (Tool.Arc, "Дуга стены"), (Tool.Door, "Дверь"), (Tool.Window, "Окно"), (Tool.Exit, "Эваковыход"), (Tool.Stair, "Лестница") })
            tools[tool] = Add(toolBar, label, () => SetTool(tool));
        Add(toolBar, "Удалить объект", Delete);
        Add(toolBar, "Стена по размерам…", () => EditWall(create: true));
        Add(toolBar, "Свойства стены…", () => EditWall(create: false));
        Add(toolBar, "Толщина…", EditThickness);
        Add(toolBar, "Стены из картинки…", TraceImage);
        var drawingBar = Toolbar(layout);
        var chain = new CheckBox { Content = "Цепочка стен", IsChecked = true, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(10, 4, 8, 4) };
        chain.Checked += (_, _) => chainWalls = true;
        chain.Unchecked += (_, _) => chainWalls = false;
        drawingBar.Children.Add(chain);
        Add(drawingBar, "Ширина лестницы…", StairOptions);
        Add(drawingBar, "Размеры окна…", WindowOptions);
        traceAccept = Add(drawingBar, "Принять стены с картинки", AcceptTrace);
        traceCancel = Add(drawingBar, "Отменить распознавание", CancelTrace);
        traceAccept.Visibility = traceCancel.Visibility = Visibility.Collapsed;
        var transformBar = Toolbar(layout);
        Add(transformBar, "Рамка · B", ArmBox);
        Add(transformBar, "Переместить · G", () => BeginTransform(Key.G));
        Add(transformBar, "Повернуть · R", () => BeginTransform(Key.R));
        Add(transformBar, "Масштаб · S", () => BeginTransform(Key.S));
        Add(transformBar, "Выровнять…", Align);
        DockPanel.SetDock(status, Dock.Bottom);
        layout.Children.Add(status);
        layout.Children.Add(canvas);

        canvas.ClickPlan = Click;
        canvas.StatusChanged = UpdateStatus;
        canvas.TransformMotion = PreviewTransform;
        canvas.TransformCancel = CancelTransform;
        canvas.BoxSelected = SelectBox;
        canvas.ConstructionMotion = PreviewConstruction;
        canvas.ConstructionCancel = EndConstruction;
        floorPicker.SelectionChanged += (_, _) =>
        {
            if (!syncingFloors && floorPicker.SelectedIndex >= 0)
                SetFloor(floorPicker.SelectedIndex);
        };
        PreviewKeyDown += OnKey;
        Closing += (_, e) => e.Cancel = !CanLeave();
        SyncFloors();
        SetTool(Tool.Select);
    }

    private void ShowHoseExample()
    {
        new HoseComparison { Owner = this }.Show();
    }

    private static WrapPanel Toolbar(DockPanel layout)
    {
        var bar = new WrapPanel { Background = Brushes.White, Margin = new Thickness(0, 0, 0, 1) };
        DockPanel.SetDock(bar, Dock.Top);
        layout.Children.Add(bar);
        return bar;
    }

    private static Button Add(Panel panel, string title, Action action)
    {
        var button = new Button
        {
            Content = title, Margin = new Thickness(3), Padding = new Thickness(10, 5, 10, 5),
            Background = Brushes.White, BorderBrush = PlanCanvas.BrushFor("#CCD8E5")
        };
        button.Click += (_, _) => action();
        panel.Children.Add(button);
        return button;
    }

    private void SetTool(Tool tool)
    {
        CancelTrace();
        CancelTransform();
        canvas.ActiveTool = tool;
        canvas.BoxArmed = false;
        canvas.Anchor = null;
        arcThrough = null;
        foreach (var (choice, button) in tools)
            button.Background = choice == tool ? PlanCanvas.BrushFor("#BFE4FB") : Brushes.White;
        Refresh();
    }

    private void SetView(bool spatial)
    {
        CancelTrace();
        CancelTransform();
        canvas.Spatial = spatial;
        canvas.Anchor = null;
        arcThrough = null;
        Refresh();
    }

    private void SetOverview(bool overview)
    {
        CancelTransform();
        canvas.Overview = overview;
        canvas.Anchor = null;
        arcThrough = null;
        Refresh();
    }

    private void SetFloor(int index)
    {
        CancelTrace();
        CancelTransform();
        canvas.Floor = index;
        canvas.Selected = null;
        canvas.Anchor = null;
        arcThrough = null;
        selectedReference = null;
        Refresh();
    }

    private void SyncFloors()
    {
        syncingFloors = true;
        floorPicker.ItemsSource = Enumerable.Range(1, Plan.Floors.Count).Select(n => $"Этаж {n}").ToArray();
        floorPicker.SelectedIndex = canvas.Floor;
        syncingFloors = false;
    }

    private void AddFloor()
    {
        if (Plan.Floors.Count >= Plan.MaxFloors)
        {
            UpdateStatus("Достигнут предел в 30 этажей.");
            return;
        }
        Remember();
        Plan.Floors.Add(new());
        SetFloor(Plan.Floors.Count - 1);
        SyncFloors();
    }

    private void Click(Point position, Element? hit)
    {
        if (transform is not null)
        {
            FinishTransform();
            return;
        }
        if (trace is not null)
            return;
        Tool tool = canvas.ActiveTool;
        if (tool == Tool.Select)
        {
            Element? picked = hit ?? Elements.Where(e =>
                Plan.Distance(e, position) <= (e.Kind == Tool.Wall ? Math.Max(.3, e.Thickness / 2) : .3))
                .OrderBy(e => e.Kind == Tool.Wall).ThenBy(e => Plan.Distance(e, position)).FirstOrDefault();
            if (picked is not null && Keyboard.Modifiers.HasFlag(ModifierKeys.Shift))
            {
                var next = canvas.Selection.ToList();
                int index = next.FindIndex(item => ReferenceEquals(item, picked));
                if (index < 0) next.Add(picked);
                else next.RemoveAt(index);
                canvas.SetSelection(next, picked);
                selectedReference = null;
            }
            else if (picked is not null || !Keyboard.Modifiers.HasFlag(ModifierKeys.Shift))
            {
                canvas.Selected = picked;
                selectedReference = picked is null ? ReferenceAt(position) : null;
            }
            Refresh();
            if (picked is null && selectedReference is null && Plan.IncomingStairs(canvas.Floor)
                .Any(stair => Plan.Distance(stair, position) <= stair.StairWidth / 2))
                UpdateStatus($"Лестница вниз · для редактирования выберите этаж {canvas.Floor}.");
            return;
        }
        if (!Plan.Inside(position))
        {
            UpdateStatus("Координаты должны быть в пределах ±100 000 м.");
            return;
        }
        if (Elements.Count >= 5000)
        {
            UpdateStatus("Достигнут предел объектов на этаже.");
            return;
        }
        if (Plan.IsOpening(tool))
        {
            AddOpening(tool, position, hit);
            return;
        }
        if (tool == Tool.Stair && canvas.Floor == Plan.MaxFloors - 1)
        {
            UpdateStatus("Достигнут предел этажей. Выберите нижний этаж.");
            return;
        }
        Point snapped = SnapConstruction(position);
        if (!Plan.Inside(snapped))
            return;
        if (canvas.Anchor is not Point start)
        {
            canvas.Anchor = snapped;
            Refresh();
            return;
        }
        if (start == snapped)
            return;
        if (tool == Tool.Arc)
        {
            if (arcThrough is null)
            {
                arcThrough = snapped;
                Refresh();
            }
            else
                InsertArc(start, arcThrough.Value, snapped);
            return;
        }
        if ((snapped - start).Length < Plan.MinLength)
        {
            UpdateStatus("Минимальная длина участка — 1 мм.");
            return;
        }
        Element element = Plan.Segment(tool, start, snapped);
        if (tool == Tool.Stair)
            element = element with { StairWidth = stairWidth };
        Insert(element);
        if (tool == Tool.Wall && chainWalls)
        {
            canvas.Anchor = snapped;
            Refresh();
        }
        if (tool == Tool.Stair)
            UpdateStatus($"Лестница соединяет этажи {canvas.Floor + 1} и {canvas.Floor + 2}.");
    }

    private Point SnapConstruction(Point position)
    {
        Tool tool = canvas.ActiveTool;
        var snapped = position;
        if (Keyboard.Modifiers.HasFlag(ModifierKeys.Shift))
            snapped = new Point(Math.Round(position.X / Plan.GridStep) * Plan.GridStep, Math.Round(position.Y / Plan.GridStep) * Plan.GridStep);
        if (Keyboard.Modifiers.HasFlag(ModifierKeys.Control))
            snapped = Elements.SelectMany(e => new[] { e.Start, e.End }).Append(new Point())
                .Where(endpoint => canvas.NearOnScreen(endpoint, position, 14))
                .OrderBy(endpoint => (endpoint - position).LengthSquared).FirstOrDefault(snapped);
        if (tool is Tool.Wall or Tool.Stair && canvas.Anchor is Point fixedStart && Keyboard.Modifiers.HasFlag(ModifierKeys.Alt))
        {
            Vector axis = position - fixedStart;
            double degrees = NearestAngle(PlanAngle(axis));
            snapped = fixedStart + AngleDirection(degrees) * axis.Length;
        }
        if (tool is Tool.Wall or Tool.Stair && canvas.Anchor is Point locked)
        {
            if (canvas.WallAxis == Key.X) snapped.Y = locked.Y;
            if (canvas.WallAxis == Key.Z) snapped.X = locked.X;
        }
        return snapped;
    }

    private void AddOpening(Tool tool, Point position, Element? hit)
    {
        var wall = hit?.Kind == Tool.Wall ? hit : Elements.Where(e => e.Kind == Tool.Wall)
            .OrderBy(e => Plan.Distance(e, position)).FirstOrDefault(e => Plan.Distance(e, position) <= Math.Max(.55, e.Thickness / 2));
        if (wall is null)
        {
            UpdateStatus("Щёлкните по стене, чтобы добавить проём.");
            return;
        }
        Vector axis = wall.End - wall.Start;
        double width = tool == Tool.Window ? windowWidth : Plan.OpeningWidth;
        double half = width / (2 * axis.Length);
        if (half > 0.5)
        {
            UpdateStatus($"Для этого проёма нужна стена длиной от {width:0.##} м.");
            return;
        }
        double center = Math.Clamp(Plan.Fraction(wall, position), half, 1 - half);
        var opening = Plan.Segment(tool, wall.Start + axis * (center - half), wall.Start + axis * (center + half));
        if (tool == Tool.Window)
            opening = opening with { Height = windowHeight, Sill = windowSill };
        if (!Plan.FitsOpening(wall, opening))
        {
            UpdateStatus("Верх окна выше стены. Измените размеры окна.");
            return;
        }
        bool overlaps = Elements.Where(e => Plan.ContainsOpening(wall, e)).Any(e => Plan.OpeningsOverlap(wall, opening, e));
        if (overlaps)
        {
            UpdateStatus("Здесь уже есть проём.");
            return;
        }
        Insert(opening);
    }

    private void Insert(Element element)
    {
        Remember();
        if (element.Kind == Tool.Stair && canvas.Floor + 1 == Plan.Floors.Count)
        {
            Plan.Floors.Add(new());
            SyncFloors();
        }
        Elements.Add(element);
        canvas.Anchor = null;
        canvas.WallAxis = Key.None;
        canvas.Selected = element;
        selectedReference = null;
        Refresh();
    }

    private void Delete()
    {
        CancelTransform();
        if (selectedReference is not null)
        {
            Remember();
            Plan.References.Remove(selectedReference);
            selectedReference = null;
            Refresh();
            return;
        }
        if (canvas.Selection.Count == 0)
            return;
        Remember();
        var walls = canvas.Selection.Where(e => e.Kind == Tool.Wall).ToArray();
        Elements.RemoveAll(canvas.Selection.Contains);
        Elements.RemoveAll(e => walls.Any(wall => Plan.ContainsOpening(wall, e))
            && !Elements.Any(wall => Plan.FitsOpening(wall, e)));
        canvas.Selected = null;
        Refresh();
    }

    private void Remember()
    {
        undo.Push(Capture());
        redo.Clear();
        revision = new object();
    }

    private Snapshot Capture() => new(new Plan
    {
        GridRadius = Plan.GridRadius,
        GridStep = Plan.GridStep,
        Floors = Plan.Floors.Select(floor => floor.ToList()).ToList(),
        References = Plan.References.ToList()
    }, canvas.Floor, revision);

    private void Restore(Stack<Snapshot> from, Stack<Snapshot> to)
    {
        CancelTransform();
        if (!from.TryPop(out var state))
            return;
        to.Push(Capture());
        canvas.Model = state.Model;
        revision = state.Revision;
        SetFloor(state.Floor);
        SyncFloors();
    }

    private void OnKey(object sender, KeyEventArgs e)
    {
        if (transform is not null && TransformKey(e.Key))
        {
            e.Handled = true;
            return;
        }
        if (trace is not null && e.Key is Key.Enter or Key.Escape)
        {
            if (e.Key == Key.Enter) AcceptTrace();
            else CancelTrace();
            e.Handled = true;
            return;
        }
        if (Keyboard.Modifiers == ModifierKeys.None && canvas.ActiveTool is Tool.Wall or Tool.Stair && canvas.Anchor is not null
            && e.Key is Key.X or Key.Y or Key.Z)
        {
            Key axis = e.Key == Key.Y ? Key.Z : e.Key;
            canvas.WallAxis = canvas.WallAxis == axis ? Key.None : axis;
            Refresh();
            if (canvas.WallAxis != Key.None)
                UpdateStatus($"Направление вдоль {(axis == Key.X ? "X" : "Y")} · укажите конец · повтор клавиши снимает ограничение");
            e.Handled = true;
            return;
        }
        if (Keyboard.Modifiers == ModifierKeys.None && e.Key is Key.A or Key.B)
        {
            if (e.Key == Key.B)
                ArmBox();
            else
            {
                SetTool(Tool.Select);
                selectedReference = null;
                canvas.SetSelection(Elements, canvas.Selected);
                Refresh();
            }
            e.Handled = true;
            return;
        }
        if (Keyboard.Modifiers == ModifierKeys.None && e.Key is Key.G or Key.R or Key.S)
        {
            BeginTransform(e.Key);
            e.Handled = true;
            return;
        }
        if (Keyboard.Modifiers == ModifierKeys.Control)
        {
            switch (e.Key)
            {
                case Key.S: Save(); break;
                case Key.O: Open(); break;
                case Key.N: New(); break;
                case Key.Z: Restore(undo, redo); break;
                case Key.Y: Restore(redo, undo); break;
                default: return;
            }
        }
        else if (e.Key == Key.Delete)
            Delete();
        else if (e.Key is Key.Escape or Key.Enter && canvas.Anchor is not null)
            EndConstruction();
        else if (e.Key == Key.Escape)
        {
            canvas.Anchor = null;
            arcThrough = null;
            canvas.Selected = null;
            canvas.BoxArmed = false;
            selectedReference = null;
            Refresh();
        }
        else
            return;
        e.Handled = true;
    }

    private bool CanLeave()
    {
        CancelTransform();
        if (saved == revision)
            return true;
        return MessageBox.Show(this, "Сохранить изменения проекта?", "ЭвакПлан", MessageBoxButton.YesNoCancel) switch
        {
            MessageBoxResult.Yes => Save(),
            MessageBoxResult.No => true,
            _ => false
        };
    }

    private void New()
    {
        if (CanLeave())
            Load(new Plan(), null);
    }

    private const string ProjectFilter = "Проект ЭвакПлан (*.evacplan)|*.evacplan";

    private void Open()
    {
        if (!CanLeave())
            return;
        var dialog = new OpenFileDialog { Filter = ProjectFilter };
        if (dialog.ShowDialog(this) != true)
            return;
        try { Load(Plan.Parse(File.ReadAllText(dialog.FileName)), dialog.FileName); }
        catch (Exception error) when (error is IOException or InvalidDataException or UnauthorizedAccessException or System.Text.Json.JsonException)
        { MessageBox.Show(this, error.Message, "Не удалось открыть проект"); }
    }

    private void Load(Plan model, string? filename)
    {
        canvas.Model = model;
        path = filename;
        saved = revision = new object();
        undo.Clear();
        redo.Clear();
        SetFloor(0);
        SyncFloors();
        canvas.ResetView();
    }

    private bool Save(bool saveAs = false)
    {
        CancelTransform();
        string? filename = path;
        if (filename is null || saveAs)
        {
            var dialog = new SaveFileDialog { Filter = ProjectFilter, DefaultExt = ".evacplan", FileName = path is null ? "План" : Path.GetFileName(path) };
            if (dialog.ShowDialog(this) != true)
                return false;
            filename = dialog.FileName;
        }
        string json = Plan.Serialize();
        string temporary = filename + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            File.WriteAllText(temporary, json);
            File.Move(temporary, filename, true);
            path = filename;
            saved = revision;
            Refresh();
            return true;
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException)
        {
            MessageBox.Show(this, error.Message, "Не удалось сохранить проект");
            return false;
        }
        finally
        {
            try { File.Delete(temporary); }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException) { }
        }
    }

    private void Refresh()
    {
        canvas.ConstructionPreview = null;
        Title = $"EvacSim 0.1.0 · {(path is null ? "Новый проект" : Path.GetFileName(path))}{(saved == revision ? "" : " *")}";
        canvas.SelectedReference = selectedReference;
        canvas.ArcThrough = arcThrough;
        canvas.Refresh();
        UpdateStatus();
    }

    private void UpdateStatus(string? message = null)
    {
        string hint = canvas.ActiveTool switch
        {
            Tool.Wall => canvas.Anchor is null ? "Укажите начало стены" : "Укажите конец · Enter / Esc — завершить, X/Y — ось, Alt — угол, Ctrl — привязка",
            Tool.Arc => canvas.Anchor is null ? "Укажите начало дуги" : arcThrough is null ? "Укажите точку на дуге" : "Укажите конец дуги",
            Tool.Stair => canvas.Anchor is null ? "Укажите нижний конец лестницы" : "Укажите верхний конец лестницы",
            Tool.Door or Tool.Exit or Tool.Window => "Укажите место на стене",
            _ => "Выбор: ЛКМ, Shift+ЛКМ, рамка B, все A"
        };
        string mode = canvas.Spatial ? "3D" : "2D";
        string navigation = canvas.Spatial ? "ПКМ — вращение" : "ПКМ — сдвиг";
        if (canvas.ActiveTool == Tool.Select && canvas.Selection.Count > 1)
            hint = $"Выбрано объектов: {canvas.Selection.Count} · G / R / S";
        if (canvas.ActiveTool == Tool.Select && canvas.Selection.Count == 1 && canvas.Selected is { Kind: Tool.Wall } wall)
            hint = $"Стена  ·  длина {(wall.End - wall.Start).Length:0.###} м  ·  высота {wall.Height:0.###} м  ·  толщина {wall.Thickness:0.###} м";
        if (canvas.ActiveTool == Tool.Select && canvas.Selection.Count == 1 && canvas.Selected is { Kind: Tool.Window } window)
            hint = $"Окно  ·  ширина {(window.End - window.Start).Length:0.###} м  ·  высота {window.Height:0.###} м  ·  от пола {window.Sill:0.###} м";
        if (selectedReference is not null && canvas.ActiveTool == Tool.Select)
            hint = $"{selectedReference.Name} · G / R / S";
        status.Text = $"{mode}  ·  Этаж {canvas.Floor + 1}  ·  {message ?? hint}  ·  {navigation}, колесо — масштаб";
    }
}

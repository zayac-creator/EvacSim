using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace EvacPlan;

internal static class FloorImageTrace
{
    private sealed class Band(int row, int from, int to)
    {
        private readonly List<int> starts = [from];
        private readonly List<int> ends = [to];
        public int First { get; } = row;
        public int Last { get; private set; } = row;
        public int From { get; private set; } = from;
        public int To { get; private set; } = to;

        public int Match(int start, int end)
        {
            int overlap = Math.Min(end, To) - Math.Max(start, From);
            return overlap >= .85 * Math.Min(end - start, To - From)
                && overlap >= .58 * Math.Max(end - start, To - From) ? overlap : -1;
        }

        public void Extend(int row, int start, int end)
        {
            Last = row;
            From = start;
            To = end;
            starts.Add(start);
            ends.Add(end);
        }

        public (int Start, int End) MedianExtent() => (starts.Order().ElementAt(starts.Count / 2),
            ends.Order().ElementAt((ends.Count - 1) / 2));
    }

    private readonly record struct Stroke(bool Horizontal, double Start, double End, double Center, int Thickness);

    internal static Element[] Extract(ImportedModel image, double minimumLength, int threshold, int minimumStroke, bool includeWindows = true)
    {
        BitmapSource bitmap = ReferenceFiles.OpenStoredImage(image.ImagePng!);
        var source = new FormatConvertedBitmap(bitmap, PixelFormats.Bgra32, null, 0);
        int width = source.PixelWidth, height = source.PixelHeight;
        byte[] rgba = new byte[width * height * 4];
        source.CopyPixels(rgba, width * 4, 0);
        bool[] ink = new bool[width * height];
        bool[] fine = new bool[ink.Length];
        for (int i = 0; i < ink.Length; i++)
        {
            int color = i * 4;
            int brightness = (rgba[color] * 11 + rgba[color + 1] * 59 + rgba[color + 2] * 30) / 100;
            brightness = (brightness * rgba[color + 3] + 255 * (255 - rgba[color + 3])) / 255;
            ink[i] = brightness <= threshold;
            fine[i] = brightness <= Math.Clamp(threshold + 75, 125, 215);
        }

        Point origin = new(image.Vertices[0].X, image.Vertices[0].Z);
        Vector x = new Vector(image.Vertices[1].X, image.Vertices[1].Z) - (Vector)origin;
        Vector y = new Vector(image.Vertices[3].X, image.Vertices[3].Z) - (Vector)origin;
        var strokes = new List<Stroke>();
        Scan(horizontal: true, width, height, x.Length / width, y.Length / height);
        Scan(horizontal: false, height, width, y.Length / height, x.Length / width);
        var merged = MergeSmallBreaks(strokes);
        var windows = includeWindows ? FindWindowRails(merged, fine, width, height) : [];
        return merged.Select(stroke => MakeWall(JoinEnds(stroke, merged)))
            .Concat(windows.Select(stroke => MakeWall(stroke) with { TraceWindow = true }))
            .Where(w => (w.End - w.Start).Length >= minimumLength - 1e-9)
            .OrderByDescending(w => (w.End - w.Start).Length).Take(500).ToArray();

        Point At(double px, double py) => origin + x * (px / width) + y * (py / height);
        Element MakeWall(Stroke stroke)
        {
            var start = stroke.Horizontal ? At(stroke.Start, stroke.Center) : At(stroke.Center, stroke.Start);
            var end = stroke.Horizontal ? At(stroke.End, stroke.Center) : At(stroke.Center, stroke.End);
            double thickness = stroke.Thickness * (stroke.Horizontal ? y.Length / height : x.Length / width);
            return Plan.Segment(Tool.Wall, start, end) with { Thickness = Math.Clamp(thickness, .02, 1.5) };
        }

        void Scan(bool horizontal, int columns, int rows, double meterAlong, double meterAcross)
        {
            if (meterAlong <= 0 || meterAcross <= 0 || minimumLength / meterAlong > columns)
                return;
            int minRun = Math.Max(4, (int)Math.Ceiling(minimumLength / meterAlong));
            var bands = new List<Band>();
            for (int row = 0; row <= rows; row++)
            {
                var next = new List<Band>();
                if (row < rows)
                {
                    bool Dark(int column) => horizontal ? ink[row * width + column] : ink[column * width + row];
                    int column = 0;
                    while (column < columns)
                    {
                        if (!Dark(column)) { column++; continue; }
                        int start = column;
                        while (column < columns && Dark(column)) column++;
                        if (column - start < minRun) continue;
                        Band? match = bands.Where(candidate => candidate.Match(start, column) >= 0)
                            .MaxBy(candidate => candidate.Match(start, column));
                        if (match is null) match = new Band(row, start, column);
                        else
                        {
                            bands.Remove(match);
                            match.Extend(row, start, column);
                        }
                        next.Add(match);
                    }
                }
                foreach (var band in bands)
                {
                    int stroke = band.Last - band.First + 1;
                    double thickness = stroke * meterAcross;
                    if (stroke < minimumStroke || thickness > 1.5)
                        continue;
                    var (from, to) = band.MedianExtent();
                    double length = (to - from) * meterAlong;
                    if (length < thickness * 1.9 || to - from < minRun)
                        continue;
                    double center = (band.First + band.Last + 1) / 2.0;
                    strokes.Add(new Stroke(horizontal, from, to, center, stroke));
                }
                bands = next;
            }
        }
    }

    private static Stroke[] FindWindowRails(Stroke[] strokes, bool[] fine, int width, int height)
    {
        if (strokes.Length < 4) return [];
        var windows = new List<Stroke>();
        foreach (bool horizontal in new[] { true, false })
        {
            Stroke[] direction = strokes.Where(s => s.Horizontal == horizontal && s.Thickness >= 6).ToArray();
            if (direction.Length < 2) continue;
            double low = direction.Min(s => s.Center);
            double high = direction.Max(s => s.Center);
            foreach (var edge in new[] { low, high }.Distinct())
            {
                var side = direction.Where(s => Math.Abs(s.Center - edge) <= 2).OrderBy(s => s.Start).ToArray();
                foreach (var (before, after) in side.Zip(side.Skip(1)))
                {
                    double gap = after.Start - before.End;
                    if (gap < 12 || Math.Abs(before.Center - after.Center) > 2
                        || Math.Max(before.Thickness, after.Thickness) > 1.6 * Math.Min(before.Thickness, after.Thickness))
                        continue;
                    int band = Math.Min(before.Thickness, after.Thickness);
                    double center = (before.Center + after.Center) / 2;
                    int first = Math.Max(0, (int)Math.Floor(center - band / 2.0));
                    int last = Math.Min(horizontal ? height : width, (int)Math.Ceiling(center + band / 2.0));
                    int span = 0, covered = 0;
                    for (int at = (int)Math.Ceiling(before.End) + 2; at < after.Start - 2; at++, span++)
                    {
                        int rails = 0;
                        for (int across = first; across < last; across++)
                            if (horizontal ? fine[across * width + at] : fine[at * width + across]) rails++;
                        if (rails >= 2 && rails < band * .8) covered++;
                    }
                    if (span > 0 && covered >= .72 * span)
                        windows.Add(new Stroke(horizontal, before.End, after.Start, center, band));
                }
            }
        }
        return windows.ToArray();
    }

    private static Stroke[] MergeSmallBreaks(List<Stroke> raw)
    {
        var merged = new List<Stroke>();
        foreach (var stroke in raw.OrderByDescending(item => item.End - item.Start).Take(1000))
        {
            int index = merged.FindIndex(item => item.Horizontal == stroke.Horizontal
                && Math.Abs(item.Center - stroke.Center) <= Math.Max(1, Math.Min(item.Thickness, stroke.Thickness) * .3)
                && Math.Max(item.Start, stroke.Start) - Math.Min(item.End, stroke.End) <= 2
                && Math.Max(item.Thickness, stroke.Thickness) <= Math.Min(item.Thickness, stroke.Thickness) * 1.6);
            if (index < 0)
                merged.Add(stroke);
            else
            {
                Stroke current = merged[index];
                merged[index] = current with { Start = Math.Min(current.Start, stroke.Start), End = Math.Max(current.End, stroke.End) };
            }
        }
        return merged.ToArray();
    }

    private static Stroke JoinEnds(Stroke stroke, Stroke[] all)
    {
        double Join(double at)
        {
            return all.Where(other => other.Horizontal != stroke.Horizontal
                    && Math.Abs(other.Center - at) <= other.Thickness * .5 + 2
                    && stroke.Center >= other.Start - stroke.Thickness * .5 - 2
                    && stroke.Center <= other.End + stroke.Thickness * .5 + 2)
                .OrderBy(other => Math.Abs(other.Center - at))
                .Select(other => other.Center).FirstOrDefault(at);
        }
        double start = Join(stroke.Start);
        double end = Join(stroke.End);
        return stroke with { Start = Math.Min(start, stroke.Start), End = Math.Max(end, stroke.End) };
    }
}

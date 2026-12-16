using System.Diagnostics;
using System.IO;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace EvacPlan;

internal static class ReferenceFiles
{
    internal const string Filter = "Все поддерживаемые форматы|*.obj;*.stl;*.dxf;*.svg;*.pdf;*.eps;*.blend;*.png;*.webp;*.jpg;*.jpeg;*.tga;*.tif;*.tiff;*.exr;*.bmp;*.hdr;*.dpx;*.jp2;*.iris;*.sgi|Чертежи и документы|*.dxf;*.svg;*.pdf;*.eps|Модели Blender и обменные форматы|*.blend;*.obj;*.stl|Изображения|*.png;*.webp;*.jpg;*.jpeg;*.tga;*.tif;*.tiff;*.exr;*.bmp;*.hdr;*.dpx;*.jp2;*.iris;*.sgi";

    public static bool IsGeometry(string ext) => ext is ".obj" or ".stl" or ".dxf" or ".svg" or ".blend";
    public static bool IsDocument(string ext) => ext is ".pdf" or ".eps";
    public static bool NeedsImageMagick(string ext) => ext is ".eps" or ".exr" or ".hdr" or ".dpx" or ".jp2" or ".iris" or ".sgi";

    public static string? FindExecutable(string name)
    {
        foreach (string folder in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(Path.PathSeparator,
            StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries))
        {
            string path = Path.Combine(folder.Trim('"'), name);
            if (Path.IsPathFullyQualified(path) && File.Exists(path))
                return path;
        }
        string programFiles = Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles);
        string blenderHome = Path.Combine(programFiles, "Blender Foundation");
        if (name == "blender.exe" && Directory.Exists(blenderHome))
            return Directory.EnumerateDirectories(blenderHome).OrderDescending()
                .Select(folder => Path.Combine(folder, name)).FirstOrDefault(File.Exists);
        if (name == "magick.exe" && Directory.Exists(programFiles))
            return Directory.EnumerateDirectories(programFiles, "ImageMagick*").OrderDescending()
                .Select(folder => Path.Combine(folder, name)).FirstOrDefault(File.Exists);
        return null;
    }

    public static ImportedModel Read(string path, int floor, double scale, bool zUp, double x, double z,
        string? blender, string? magick, string? poppler, int page)
    {
        string ext = Path.GetExtension(path).ToLowerInvariant();
        if (IsGeometry(ext) && ext != ".blend")
            return ModelImport.Read(path, floor, scale, zUp, x, z);
        if (new FileInfo(path).Length > 128 * 1024 * 1024)
            throw new InvalidDataException("Размер исходного файла превышает 128 МБ.");
        if (!IsGeometry(ext) && !IsDocument(ext) && !NeedsImageMagick(ext))
        {
            try
            {
                var bitmap = ext == ".tga" ? DecodeTga(path) : DecodeFile(path);
                return Picture(path, bitmap, floor, scale, x, z);
            }
            catch (Exception error) when (error is NotSupportedException or FileFormatException)
            {
                if (magick is null)
                    throw new InvalidDataException("Windows не смогла открыть изображение. Установите подходящий кодек или ImageMagick.", error);
            }
        }
        string folder = Path.Combine(Path.GetTempPath(), $"evacplan-import-{Guid.NewGuid():N}");
        Directory.CreateDirectory(folder);
        string outputImage = Path.Combine(folder, "reference.png");
        string obj = Path.Combine(folder, "reference.obj");
        string script = Path.Combine(folder, "export.py");
        try
        {
            if (ext == ".blend")
            {
                if (blender is null)
                    throw new InvalidDataException("Для открытия .blend нужен установленный Blender.");
                File.WriteAllText(script, BlenderScript);
                Run(blender, "--background", "--factory-startup", "--disable-autoexec", path,
                    "--python-exit-code", "2", "--python", script, "--", obj);
                return ModelImport.Read(obj, floor, scale, true, x, z) with { Name = Path.GetFileName(path) };
            }
            if (ext == ".pdf" && poppler is not null)
                Run(poppler, "-f", page.ToString(System.Globalization.CultureInfo.InvariantCulture), "-l",
                    page.ToString(System.Globalization.CultureInfo.InvariantCulture), "-singlefile", "-scale-to", "2400", "-png",
                    path, Path.Combine(folder, "reference"));
            else
            {
                if (magick is null)
                    throw new InvalidDataException("Установите ImageMagick. Для PDF и EPS также может потребоваться Ghostscript.");
                string image = ext == ".pdf" ? path + $"[{page - 1}]" : path;
                if (ext == ".iris")
                    image = "sgi:" + image;
                Run(magick, "-limit", "memory", "256MiB", "-limit", "map", "512MiB", "-limit", "disk", "1GiB",
                    "-density", "144", image, "-thumbnail", "2400x2400>", "-colorspace", "sRGB", "-append", outputImage);
            }
            if (!File.Exists(outputImage))
                throw new InvalidDataException("Конвертер не создал изображение. Проверьте номер страницы и формат файла.");
            return Picture(path, DecodeFile(outputImage), floor, scale, x, z);
        }
        finally
        {
            foreach (string file in Directory.EnumerateFiles(folder))
                File.Delete(file);
            Directory.Delete(folder);
        }
    }

    private static void Run(string executable, params string[] arguments)
    {
        var start = new ProcessStartInfo(executable)
        {
            UseShellExecute = false, CreateNoWindow = true, RedirectStandardError = true, RedirectStandardOutput = true
        };
        foreach (string argument in arguments)
            start.ArgumentList.Add(argument);
        using var process = Process.Start(start) ?? throw new InvalidDataException("Не удалось запустить конвертер.");
        var errors = process.StandardError.ReadToEndAsync();
        var output = process.StandardOutput.ReadToEndAsync();
        if (!process.WaitForExit(90_000))
        {
            process.Kill(entireProcessTree: true);
            process.WaitForExit();
            throw new InvalidDataException("Конвертация не завершилась за 90 секунд.");
        }
        if (process.ExitCode != 0)
        {
            string detail = errors.GetAwaiter().GetResult().Trim();
            if (detail.Length == 0)
                detail = output.GetAwaiter().GetResult().Trim();
            detail = detail.Length <= 900 ? detail : detail[^900..];
            throw new InvalidDataException($"{Path.GetFileName(executable)} завершился с ошибкой. {detail}");
        }
    }

    private static BitmapSource DecodeFile(string path)
    {
        using var input = File.OpenRead(path);
        var decoder = BitmapDecoder.Create(input, BitmapCreateOptions.DelayCreation | BitmapCreateOptions.PreservePixelFormat, BitmapCacheOption.None);
        BitmapFrame frame = decoder.Frames[0];
        int width = frame.PixelWidth;
        int height = frame.PixelHeight;
        if (width <= 0 || height <= 0)
            throw new InvalidDataException("Пустое изображение.");
        if ((long)width * height > 50_000_000)
            throw new InvalidDataException("Изображение превышает 50 мегапикселей.");
        var buffer = new CachedBitmap(frame, BitmapCreateOptions.None, BitmapCacheOption.OnLoad);
        buffer.Freeze();
        return buffer;
    }

    private static BitmapSource DecodeTga(string path)
    {
        using var reader = new BinaryReader(File.OpenRead(path));
        int id = reader.ReadByte();
        int colorMap = reader.ReadByte();
        int type = reader.ReadByte();
        reader.BaseStream.Position = 12;
        int width = reader.ReadUInt16();
        int height = reader.ReadUInt16();
        int depth = reader.ReadByte();
        int orientation = reader.ReadByte();
        if (colorMap != 0 || type is not (2 or 10) || depth is not (24 or 32) || width < 1 || height < 1
            || (long)width * height > 25_000_000)
            throw new NotSupportedException("Поддерживается TGA RGB/RGBA без палитры.");
        reader.BaseStream.Position += id;
        byte[] pixels = new byte[width * height * 4];
        int total = width * height;
        int index = 0;
        while (index < total)
        {
            int header = type == 10 ? reader.ReadByte() : 0;
            int run = (header & 127) + 1;
            bool repeated = (header & 128) != 0;
            if (index + run > total)
                throw new InvalidDataException("Повреждённый блок TGA.");
            byte b = 0, g = 0, r = 0, a = 255;
            for (int i = 0; i < run; i++, index++)
            {
                if (i == 0 || !repeated)
                {
                    b = reader.ReadByte();
                    g = reader.ReadByte();
                    r = reader.ReadByte();
                    if (depth == 32)
                    {
                        byte alpha = reader.ReadByte();
                        if ((orientation & 15) > 0) a = alpha;
                    }
                }
                int x = index % width;
                int y = index / width;
                if ((orientation & 16) != 0) x = width - 1 - x;
                if ((orientation & 32) == 0) y = height - 1 - y;
                int at = (y * width + x) * 4;
                pixels[at] = b; pixels[at + 1] = g; pixels[at + 2] = r; pixels[at + 3] = a;
            }
        }
        var image = BitmapSource.Create(width, height, 96, 96, PixelFormats.Bgra32, null, pixels, width * 4);
        image.Freeze();
        return image;
    }

    private static ImportedModel Picture(string path, BitmapSource bitmap, int floor, double scale, double x, double z)
    {
        double width = bitmap.PixelWidth * scale;
        double length = bitmap.PixelHeight * scale;
        double reduction = Math.Min(1, 2000.0 / Math.Max(bitmap.PixelWidth, bitmap.PixelHeight));
        if (reduction < 1)
            bitmap = new TransformedBitmap(bitmap, new ScaleTransform(reduction, reduction));
        var encoder = new PngBitmapEncoder();
        encoder.Frames.Add(BitmapFrame.Create(new FormatConvertedBitmap(bitmap, PixelFormats.Bgra32, null, 0)));
        using var store = new MemoryStream();
        encoder.Save(store);
        var model = new ImportedModel(Path.GetFileName(path), floor,
            [new(x, 0, z), new(x + width, 0, z), new(x + width, 0, z + length), new(x, 0, z + length)], [], [])
            { ImagePng = store.ToArray() };
        if (!model.IsValid(floor + 1))
            throw new InvalidDataException("Изображение слишком большое для проекта или его координаты вне допустимых пределов.");
        return model;
    }

    internal static BitmapSource OpenStoredImage(byte[] png)
    {
        using var data = new MemoryStream(png, writable: false);
        return PngBitmapDecoder.Create(data, BitmapCreateOptions.PreservePixelFormat, BitmapCacheOption.OnLoad).Frames[0];
    }

    private const string BlenderScript = """
        import bpy, sys
        deps = bpy.context.evaluated_depsgraph_get()
        with open(sys.argv[-1], 'w', encoding='utf-8') as out:
            count = 0
            def vertices(points, matrix):
                global count
                start = count + 1
                for point in points:
                    p = matrix @ point
                    out.write('v %.9g %.9g %.9g\n' % tuple(p))
                    count += 1
                    if count > 300000:
                        raise RuntimeError('Too many vertices')
                return start
            for source in bpy.context.scene.objects:
                obj = source.evaluated_get(deps)
                if obj.type in {'MESH', 'CURVE', 'SURFACE', 'FONT', 'META'}:
                    mesh = obj.to_mesh()
                    if mesh is None:
                        continue
                    base = vertices((v.co for v in mesh.vertices), obj.matrix_world)
                    mesh.calc_loop_triangles()
                    for tri in mesh.loop_triangles:
                        out.write('f %d %d %d\n' % tuple(base + i for i in tri.vertices))
                    if not mesh.polygons:
                        for edge in mesh.edges:
                            out.write('l %d %d\n' % tuple(base + i for i in edge.vertices))
                    obj.to_mesh_clear()
                elif obj.type in {'GREASEPENCIL', 'GPENCIL'}:
                    for layer in obj.data.layers:
                        if getattr(layer, 'hide', False):
                            continue
                        modern = hasattr(layer, 'current_frame')
                        frame = layer.current_frame() if modern else layer.active_frame
                        if frame is None:
                            continue
                        matrix = obj.matrix_world
                        if modern and hasattr(layer, 'matrix_local'):
                            matrix = matrix @ layer.matrix_local
                        for stroke in (frame.drawing.strokes if modern else frame.strokes):
                            base = vertices((p.position if modern else p.co for p in stroke.points), matrix)
                            if len(stroke.points) > 1:
                                ids = [str(i) for i in range(base, count + 1)]
                                if getattr(stroke, 'cyclic', getattr(stroke, 'use_cyclic', False)):
                                    ids.append(str(base))
                                out.write('l ' + ' '.join(ids) + '\n')
        """;
}

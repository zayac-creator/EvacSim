using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace EvacPlan;

internal sealed class HoseComparison : Window
{
    public HoseComparison()
    {
        Title = "Пример пожарного крана · сравнение покрытия";
        Width = 1000;
        Height = 560;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;
        Content = new Image
        {
            Source = new BitmapImage(new Uri("pack://application:,,,/data/equipment-pilot/worst-hose.png")),
            Stretch = Stretch.Uniform
        };
    }
}

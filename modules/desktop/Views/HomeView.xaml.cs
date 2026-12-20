using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Media;
using Zhuiguang.ViewModels;

namespace Zhuiguang
{
    public partial class HomeView : UserControl
    {
        public HomeView()
        {
            InitializeComponent();
        }

        private bool Animated => (DataContext as ShellViewModel)?.Settings.Motion == true;

        private void OnModeChecked(object sender, RoutedEventArgs e)
        {
            // Move the same white selection surface across the two equal columns.
            var oldX = Grid.GetColumn(Selection) * Selection.ActualWidth + ModeShift.X;
            var column = sender == Navigate ? 0 : 1;
            Grid.SetColumn(Selection, column);
            ModeShift.BeginAnimation(TranslateTransform.XProperty, Animated && IsLoaded
                ? Transitions.Create(oldX - column * Selection.ActualWidth, 0, 240) : null);
        }

        private void HoverStart(object sender, MouseEventArgs e)
        {
            var from = StartShift.Y;
            var to = Animated && Start.IsMouseOver ? -2 : 0;
            StartShift.Y = to;
            StartShift.BeginAnimation(TranslateTransform.YProperty, Animated ? Transitions.Create(from, to, 150) : null);
        }
    }
}

using System.Collections.Specialized;
using System.Windows.Controls;

namespace Zhuiguang
{
    public partial class HistoryView : UserControl
    {
        public HistoryView()
        {
            InitializeComponent();
            ((INotifyCollectionChanged)LogList.Items).CollectionChanged += (s, e) => LogScroll.ScrollToTop();
        }
    }
}

using System.Collections.ObjectModel;
using Zhuiguang.Models;

namespace Zhuiguang.ViewModels
{
    internal sealed class HistoryViewModel : ObservableObject
    {
        public ObservableCollection<HistoryEntry> Entries { get; } = new ObservableCollection<HistoryEntry>();
        public bool IsEmpty => Entries.Count == 0;
        public bool HasEntries => !IsEmpty;

        internal void Add(string description)
        {
            Entries.Insert(0, new HistoryEntry(description));
            if (Entries.Count != 1) return;
            Notify(nameof(IsEmpty));
            Notify(nameof(HasEntries));
        }
    }
}

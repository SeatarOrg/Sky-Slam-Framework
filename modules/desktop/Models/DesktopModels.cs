using System;

namespace Zhuiguang.Models
{
    internal sealed class MapInfo
    {
        public string Id { get; }
        public string Name { get; }
        public bool SupportsNavigation { get; }
        public bool SupportsObservation { get; }

        internal MapInfo(string id, string name, bool navigation, bool observation)
        {
            Id = id;
            Name = name;
            SupportsNavigation = navigation;
            SupportsObservation = observation;
        }
    }

    internal sealed class WindowInfo
    {
        public string Id { get; }
        public string Title { get; }
        public bool Capturable { get; }

        internal WindowInfo(string id, string title, bool capturable)
        {
            Id = id;
            Title = title;
            Capturable = capturable;
        }
    }

    internal sealed class HistoryEntry
    {
        public string Time { get; } = DateTime.Now.ToString("HH:mm:ss");
        public string Description { get; }
        internal HistoryEntry(string description) { Description = description; }
    }
}

using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using Zhuiguang.Models;
using Zhuiguang.Services;

namespace Zhuiguang.ViewModels
{
    internal sealed class MapChoice
    {
        internal MapInfo Map { get; }
        public string Label { get; }
        public bool Enabled { get; }

        internal MapChoice(MapInfo map, bool navigation, string selectedId)
        {
            Map = map;
            Enabled = navigation ? map.SupportsNavigation : map.SupportsObservation;
            Label = map.Name + (!Enabled ? "  ·  当前模式不可用" : map.Id == selectedId ? "  ✓" : "");
        }
    }

    internal sealed class MapViewModel : ObservableObject
    {
        private static readonly MapInfo DefaultMap = new MapInfo("yu_jing", "遇境", true, true);
        private readonly SessionService session;
        private List<MapInfo> maps;
        private bool navigation = true;
        private MapInfo selected = DefaultMap;
        public MapInfo Selected => selected;
        public string AccessibleName => "当前地图，" + selected.Name;
        public ObservableCollection<MapChoice> Choices { get; } = new ObservableCollection<MapChoice>();
        public bool IsEmpty => maps != null && maps.Count == 0;
        public RelayCommand SelectCommand { get; }
        internal event Action SelectedMapChanged;

        internal MapViewModel(SessionService session)
        {
            this.session = session;
            SelectCommand = new RelayCommand(item =>
            {
                var choice = item as MapChoice;
                if (choice == null || !choice.Enabled || !Choices.Contains(choice)) return;
                Select(choice.Map);
                SelectedMapChanged?.Invoke();
            });
        }

        internal void SetMode(bool isNavigation)
        {
            navigation = isNavigation;
            if (navigation) Select(DefaultMap);
            RefreshChoices();
        }

        private void Select(MapInfo map)
        {
            if (Set(ref selected, map, nameof(Selected))) Notify(nameof(AccessibleName));
        }

        internal void Load()
        {
            RefreshChoices();
            session.ListMaps(items => { maps = items; RefreshChoices(); });
        }

        private void RefreshChoices()
        {
            if (maps == null) return;
            Choices.Clear();
            foreach (var map in maps) Choices.Add(new MapChoice(map, navigation, Selected.Id));
            Notify(nameof(IsEmpty));
        }
    }
}

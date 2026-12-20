using System;
using System.Windows.Input;

namespace Zhuiguang.ViewModels
{
    internal sealed class RelayCommand : ICommand
    {
        private readonly Action<object> execute;
        private readonly Func<bool> enabled;

        internal RelayCommand(Action execute, Func<bool> enabled = null)
            : this(_ => execute(), enabled) { }

        internal RelayCommand(Action<object> execute, Func<bool> enabled = null)
        {
            this.execute = execute;
            this.enabled = enabled;
        }

        public event EventHandler CanExecuteChanged;
        public bool CanExecute(object parameter) => enabled == null || enabled();
        public void Execute(object parameter)
        {
            if (CanExecute(parameter)) execute(parameter);
        }
        internal void Refresh() => CanExecuteChanged?.Invoke(this, EventArgs.Empty);
    }
}

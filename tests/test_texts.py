import importlib
import pkgutil

from bot import texts


def _modules():
    for info in pkgutil.iter_modules(texts.__path__):
        yield importlib.import_module(f"{texts.__name__}.{info.name}")


def _public(module):
    return {name: value for name, value in vars(module).items() if name.isupper()}


def test_names_do_not_clash():
    # Один и тот же текст в разных файлах затёр бы другой в bot.texts незаметно.
    seen = {}
    for module in _modules():
        for name, value in _public(module).items():
            if name in seen:
                other, other_value = seen[name]
                # Импорт из другого файла (тот же объект) — не конфликт.
                assert value is other_value, f"{name}: в {other} и в {module.__name__}"
            seen[name] = (module.__name__, value)


def test_all_texts_exported():
    exported = _public(texts)
    for module in _modules():
        for name, value in _public(module).items():
            assert exported.get(name) is value, f"{module.__name__}.{name} нет в bot.texts"

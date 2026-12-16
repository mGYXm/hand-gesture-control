"""Запуск Жестофуфелинатора с веб-камерой, телефоном или демонстрацией."""
import argparse


def main():
    parser = argparse.ArgumentParser(description='Жестофуфелинатор — управление интерфейсом жестами')
    source = parser.add_mutually_exclusive_group()
    source.add_argument('--webcam', nargs='?', const=0, type=int, choices=range(10),
                        help='Подключить веб-камеру по номеру (по умолчанию 0)')
    source.add_argument('--phone', action='store_true', help='Сразу показать QR-код подключения телефона')
    source.add_argument('--demo', action='store_true', help='Демонстрация на фотографиях без системных команд')
    args = parser.parse_args()

    from desktop import launch
    launch(demo=args.demo, phone=args.phone, webcam=args.webcam)


if __name__ == '__main__':
    main()

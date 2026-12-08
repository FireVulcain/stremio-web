// Fork addition: "Vitesse 1,5x" on screen after D or S. See CUSTOM.md.

import React from 'react';
import classNames from 'classnames';
import { Transition } from 'stremio/components';
import { formatSpeed } from './speed';
import styles from './SpeedOsd.less';

type Props = {
    className?: string,
    shown: boolean,
    speed: number | null,
};

const SpeedOsd = ({ className, shown, speed }: Props) => (
    <Transition when={shown && speed !== null} name={'fade'} duration={300}>
        <div className={classNames(className, styles['speed-osd-container'])}>
            <div className={styles['speed-osd']}>
                {speed !== null ? `Vitesse ${formatSpeed(speed)}x` : null}
            </div>
        </div>
    </Transition>
);

export default SpeedOsd;

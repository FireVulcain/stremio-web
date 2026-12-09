// Fork addition: speed menu in steps of 0.1, from 0.5 to 3. See CUSTOM.md.
//
// Same props as the upstream SpeedMenu, which the Player imports from here.
// From top to bottom: the current speed between - and + (0.1 each), the
// slider, then one row of presets ending with "Défaut", the start speed read
// from mpv.conf (see readDefaultSpeed), shown only when it is known.
//
// Feature "speed" (src/custom/features.ts) off: upstream's own menu.

import React, { forwardRef, memo, useCallback, useMemo } from 'react';
import classNames from 'classnames';
import { useTranslation } from 'react-i18next';
import Icon from '@stremio/stremio-icons/react';
import { Button } from 'stremio/components';
import Slider from 'stremio/components/Slider';
import { formatRate, formatSpeed, MAX_SPEED, MIN_SPEED, PRESETS, readDefaultSpeed, roundSpeed, sameSpeed, sessionStore, SPEED_STEP, stepSpeed } from './speed';
import styles from './SpeedMenu.less';
import UpstreamSpeedMenu from 'stremio/routes/Player/SpeedMenu';
import { isFeatureEnabled } from '../features';
import { useFeatureState } from '../useFeatures';

type Props = {
    className?: string,
    playbackSpeed: number | null,
    onPlaybackSpeedChanged?: (speed: number) => void,
};

const SpeedMenu = forwardRef<HTMLDivElement, Props>(({ className, playbackSpeed, onPlaybackSpeedChanged }, ref) => {
    const { t } = useTranslation();
    // The menu is mounted each time it opens, so this is read afresh.
    const defaultSpeed = useMemo(() => readDefaultSpeed(sessionStore()), []);

    const onMouseDown = useCallback((event: React.MouseEvent) => {
        (event.nativeEvent as MouseEvent & { speedMenuClosePrevented?: boolean }).speedMenuClosePrevented = true;
    }, []);

    const onSpeedChanged = useCallback((value: number) => {
        if (typeof onPlaybackSpeedChanged === 'function') {
            onPlaybackSpeedChanged(roundSpeed(value));
        }
    }, [onPlaybackSpeedChanged]);

    const onDecrease = useCallback(() => {
        if (playbackSpeed !== null) onSpeedChanged(stepSpeed(playbackSpeed, -1));
    }, [playbackSpeed, onSpeedChanged]);

    const onIncrease = useCallback(() => {
        if (playbackSpeed !== null) onSpeedChanged(stepSpeed(playbackSpeed, 1));
    }, [playbackSpeed, onSpeedChanged]);

    const onSpeedButtonClick = useCallback((event: React.MouseEvent<HTMLElement>) => {
        onSpeedChanged(Number(event.currentTarget.dataset.rate));
    }, [onSpeedChanged]);

    const decreaseDisabled = playbackSpeed === null || playbackSpeed <= MIN_SPEED;
    const increaseDisabled = playbackSpeed === null || playbackSpeed >= MAX_SPEED;

    return (
        <div ref={ref} className={classNames(className, styles['speed-menu-container'])} onMouseDown={onMouseDown}>
            <div className={styles['title']}>
                {t('PLAYBACK_SPEED')}
            </div>
            <div className={styles['main-container']}>
                <div className={styles['stepper']}>
                    <Button
                        className={classNames(styles['step-button'], { 'disabled': decreaseDisabled })}
                        title={'-0,1'}
                        onClick={onDecrease}
                    >
                        <Icon className={styles['icon']} name={'remove'} />
                    </Button>
                    <div className={styles['speed-value']}>
                        {playbackSpeed !== null ? `${formatSpeed(playbackSpeed)}x` : '--'}
                    </div>
                    <Button
                        className={classNames(styles['step-button'], { 'disabled': increaseDisabled })}
                        title={'+0,1'}
                        onClick={onIncrease}
                    >
                        <Icon className={styles['icon']} name={'add'} />
                    </Button>
                </div>
                <Slider
                    className={styles['slider']}
                    value={playbackSpeed}
                    minimumValue={MIN_SPEED}
                    maximumValue={MAX_SPEED}
                    stepValue={SPEED_STEP}
                    onSlide={onSpeedChanged}
                    onComplete={onSpeedChanged}
                />
                <div className={styles['options-container']}>
                    {
                        PRESETS.map((rate) => (
                            <Button
                                key={rate}
                                className={classNames(styles['speed-button'], { [styles['active']]: sameSpeed(rate, playbackSpeed) })}
                                data-rate={rate}
                                onClick={onSpeedButtonClick}
                            >
                                {`${formatRate(rate)}x`}
                            </Button>
                        ))
                    }
                    {
                        defaultSpeed !== null ?
                            <Button
                                className={classNames(styles['speed-button'], styles['default-button'], { [styles['active']]: sameSpeed(defaultSpeed, playbackSpeed) })}
                                title={'Vitesse de départ, celle de mpv.conf'}
                                data-rate={defaultSpeed}
                                onClick={onSpeedButtonClick}
                            >
                                {`Défaut ${formatRate(defaultSpeed)}x`}
                            </Button>
                            :
                            null
                    }
                </div>
            </div>
        </div>
    );
});

SpeedMenu.displayName = 'SpeedMenu';

const PersoSpeedMenu = memo(SpeedMenu);

const ForkSpeedMenu = forwardRef<HTMLDivElement, Props>((props, ref) => (
    isFeatureEnabled('speed', useFeatureState()) ?
        <PersoSpeedMenu ref={ref} {...props} />
        :
        <UpstreamSpeedMenu ref={ref} {...props} />
));

ForkSpeedMenu.displayName = 'ForkSpeedMenu';

export default memo(ForkSpeedMenu);

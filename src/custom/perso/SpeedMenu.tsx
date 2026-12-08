// Fork addition: speed menu in steps of 0.1, from 0.5 to 3. See CUSTOM.md.
//
// Same props as the upstream SpeedMenu, which the Player imports from here.
// Buttons are laid out one row per whole number and one column per tenth, so
// 0.5, 1.5 and 2.5 sit in the same column.

import React, { forwardRef, memo, useCallback } from 'react';
import classNames from 'classnames';
import { useTranslation } from 'react-i18next';
import { Button } from 'stremio/components';
import Slider from 'stremio/components/Slider';
import { formatSpeed, MAX_SPEED, MIN_SPEED, RATES, roundSpeed, sameSpeed, SPEED_STEP } from './speed';
import styles from './SpeedMenu.less';

type Props = {
    className?: string,
    playbackSpeed: number | null,
    onPlaybackSpeedChanged?: (speed: number) => void,
};

const gridPlace = (rate: number) => {
    const tenths = Math.round(rate * 10);
    return { gridRow: Math.floor(tenths / 10) + 1, gridColumn: (tenths % 10) + 1 };
};

const SpeedMenu = forwardRef<HTMLDivElement, Props>(({ className, playbackSpeed, onPlaybackSpeedChanged }, ref) => {
    const { t } = useTranslation();

    const onMouseDown = useCallback((event: React.MouseEvent) => {
        (event.nativeEvent as MouseEvent & { speedMenuClosePrevented?: boolean }).speedMenuClosePrevented = true;
    }, []);

    const onSpeedChanged = useCallback((value: number) => {
        if (typeof onPlaybackSpeedChanged === 'function') {
            onPlaybackSpeedChanged(roundSpeed(value));
        }
    }, [onPlaybackSpeedChanged]);

    const onSpeedButtonClick = useCallback((event: React.MouseEvent<HTMLElement>) => {
        onSpeedChanged(Number(event.currentTarget.dataset.rate));
    }, [onSpeedChanged]);

    return (
        <div ref={ref} className={classNames(className, styles['speed-menu-container'])} onMouseDown={onMouseDown}>
            <div className={styles['title']}>
                {t('PLAYBACK_SPEED')}
            </div>
            <div className={styles['main-container']}>
                <div className={styles['top-container']}>
                    <div className={styles['speed-title']}>
                        {playbackSpeed !== null ? `${formatSpeed(playbackSpeed)}x` : null}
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
                </div>
                <div className={styles['options-container']}>
                    {
                        RATES.map((rate) => (
                            <Button
                                key={rate}
                                className={classNames(styles['speed-button'], { [styles['active']]: sameSpeed(rate, playbackSpeed) })}
                                style={gridPlace(rate)}
                                title={`${formatSpeed(rate)}x`}
                                data-rate={rate}
                                onClick={onSpeedButtonClick}
                            >
                                {formatSpeed(rate)}
                            </Button>
                        ))
                    }
                </div>
            </div>
        </div>
    );
});

SpeedMenu.displayName = 'SpeedMenu';

export default memo(SpeedMenu);

using ErsatzTV.Core.Domain;
using ErsatzTV.Core.Domain.Filler;
using ErsatzTV.Core.Interfaces.Scheduling;
using ErsatzTV.Core.Scheduling;
using Microsoft.Extensions.Logging;
using NSubstitute;
using NUnit.Framework;
using Serilog;
using Shouldly;
using ILogger = Microsoft.Extensions.Logging.ILogger;

namespace ErsatzTV.Core.Tests.Scheduling;

[TestFixture]
public class PlayoutModeSchedulerBaseTests : SchedulerTestBase
{
    [SetUp]
    public void SetUp()
    {
        _cancellationToken = new CancellationTokenSource(TimeSpan.FromSeconds(10)).Token;
        _scheduler = new TestScheduler();
    }

    private CancellationToken _cancellationToken;
    private PlayoutModeSchedulerBase<ProgramScheduleItem> _scheduler;

    [TestFixture]
    public class AddFiller : PlayoutModeSchedulerBaseTests
    {
        [Test]
        public void Should_Not_Crash_Mid_Roll_Zero_Chapters()
        {
            Collection collectionOne = TwoItemCollection(1, 2, TimeSpan.FromHours(1));

            var scheduleItem = new ProgramScheduleItemOne
            {
                MidRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.MidRoll,
                    FillerMode = FillerMode.Pad,
                    PadToNearestMinute = 15
                }
            };

            var scheduleItemsEnumerator = new OrderedScheduleItemsEnumerator(
                new List<ProgramScheduleItem> { scheduleItem },
                new CollectionEnumeratorState());

            var enumerator = new ChronologicalMediaCollectionEnumerator(
                collectionOne.MediaItems,
                new CollectionEnumeratorState());

            PlayoutBuilderState startState = StartState(scheduleItemsEnumerator);

            List<PlayoutItem> playoutItems = _scheduler
                .AddFiller(
                    startState,
                    CollectionEnumerators(scheduleItem, enumerator),
                    scheduleItem,
                    new PlayoutItem(),
                    new List<MediaChapter>(),
                    new PlayoutBuildWarnings(),
                    new Random(),
                    _cancellationToken);

            playoutItems.Count.ShouldBe(1);
        }

        [Test]
        public void Should_Not_Crash_Mid_Roll_One_Chapter()
        {
            Collection collectionOne = TwoItemCollection(1, 2, TimeSpan.FromHours(1));

            var scheduleItem = new ProgramScheduleItemOne
            {
                Id = 1,
                Index = 1,
                Collection = collectionOne,
                CollectionId = collectionOne.Id,
                StartTime = null,
                PlaybackOrder = PlaybackOrder.Chronological,
                TailFiller = null,
                FallbackFiller = null,
                MidRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.MidRoll,
                    FillerMode = FillerMode.Pad,
                    PadToNearestMinute = 15
                }
            };

            var scheduleItemsEnumerator = new OrderedScheduleItemsEnumerator(
                new List<ProgramScheduleItem> { scheduleItem },
                new CollectionEnumeratorState());

            var enumerator = new ChronologicalMediaCollectionEnumerator(
                collectionOne.MediaItems,
                new CollectionEnumeratorState());

            PlayoutBuilderState startState = StartState(scheduleItemsEnumerator);

            Dictionary<CollectionKey, IMediaCollectionEnumerator> enumerators = CollectionEnumerators(
                scheduleItem,
                enumerator);

            // too lazy to make another enumerator for the filler that we don't want
            enumerators.Add(CollectionKey.ForFillerPreset(scheduleItem.MidRollFiller), enumerator);

            List<PlayoutItem> playoutItems = _scheduler
                .AddFiller(
                    startState,
                    enumerators,
                    scheduleItem,
                    new PlayoutItem(),
                    new List<MediaChapter> { new() },
                    new PlayoutBuildWarnings(),
                    new Random(),
                    _cancellationToken);

            playoutItems.Count.ShouldBe(1);
        }

        [Test]
        public void Should_Schedule_Mid_Roll_Count_Filler_Correctly()
        {
            Collection collectionOne = TwoItemCollection(1, 2, TimeSpan.FromHours(1));
            Collection collectionTwo = TwoItemCollection(3, 4, TimeSpan.FromMinutes(5));

            var scheduleItem = new ProgramScheduleItemOne
            {
                Id = 1,
                Index = 1,
                Collection = collectionOne,
                CollectionId = collectionOne.Id,
                StartTime = null,
                PlaybackOrder = PlaybackOrder.Chronological,
                TailFiller = null,
                FallbackFiller = null,
                MidRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.MidRoll,
                    FillerMode = FillerMode.Count,
                    PadToNearestMinute = 60, // this should be ignored
                    Count = 1
                }
            };

            var scheduleItemsEnumerator = new OrderedScheduleItemsEnumerator(
                new List<ProgramScheduleItem> { scheduleItem },
                new CollectionEnumeratorState());

            var enumerator = new ChronologicalMediaCollectionEnumerator(
                collectionOne.MediaItems,
                new CollectionEnumeratorState());

            var fillerEnumerator = new ChronologicalMediaCollectionEnumerator(
                collectionTwo.MediaItems,
                new CollectionEnumeratorState());

            PlayoutBuilderState startState = StartState(scheduleItemsEnumerator);

            Dictionary<CollectionKey, IMediaCollectionEnumerator> enumerators = CollectionEnumerators(
                scheduleItem,
                enumerator);

            enumerators.Add(CollectionKey.ForFillerPreset(scheduleItem.MidRollFiller), fillerEnumerator);

            List<PlayoutItem> playoutItems = _scheduler
                .AddFiller(
                    startState,
                    enumerators,
                    scheduleItem,
                    new PlayoutItem
                    {
                        MediaItemId = 1,
                        Start = startState.CurrentTime.UtcDateTime,
                        Finish = startState.CurrentTime.AddHours(1).UtcDateTime
                    },
                    new List<MediaChapter>
                    {
                        new() { StartTime = TimeSpan.Zero, EndTime = TimeSpan.FromMinutes(6) },
                        new() { StartTime = TimeSpan.FromMinutes(6), EndTime = TimeSpan.FromMinutes(60) }
                    },
                    new PlayoutBuildWarnings(),
                    new Random(),
                    _cancellationToken);

            playoutItems.Count.ShouldBe(3);
            playoutItems[0].MediaItemId.ShouldBe(1);
            playoutItems[0].StartOffset.ShouldBe(startState.CurrentTime);
            playoutItems[1].MediaItemId.ShouldBe(3);
            playoutItems[1].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(6));
            playoutItems[2].MediaItemId.ShouldBe(1);
            playoutItems[2].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(11));
        }

        [Test]
        public void Should_Use_Seeded_Random_For_Random_Count_Filler()
        {
            Collection collectionOne = TwoItemCollection(1, 2, TimeSpan.FromHours(1));
            Collection collectionTwo = TwoItemCollection(3, 4, TimeSpan.FromMinutes(5));

            var scheduleItem = new ProgramScheduleItemOne
            {
                Id = 1,
                Index = 1,
                Collection = collectionOne,
                CollectionId = collectionOne.Id,
                StartTime = null,
                PlaybackOrder = PlaybackOrder.Chronological,
                PreRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.PreRoll,
                    FillerMode = FillerMode.RandomCount,
                    Count = 100
                }
            };

            const int SEED = 12345;
            int expectedFillerCount = new Random(SEED).Next(101);

            for (var build = 0; build < 2; build++)
            {
                var scheduleItemsEnumerator = new OrderedScheduleItemsEnumerator(
                    new List<ProgramScheduleItem> { scheduleItem },
                    new CollectionEnumeratorState());

                var enumerator = new ChronologicalMediaCollectionEnumerator(
                    collectionOne.MediaItems,
                    new CollectionEnumeratorState());

                var fillerEnumerator = new ChronologicalMediaCollectionEnumerator(
                    collectionTwo.MediaItems,
                    new CollectionEnumeratorState());

                PlayoutBuilderState startState = StartState(scheduleItemsEnumerator);

                Dictionary<CollectionKey, IMediaCollectionEnumerator> enumerators = CollectionEnumerators(
                    scheduleItem,
                    enumerator);

                enumerators.Add(CollectionKey.ForFillerPreset(scheduleItem.PreRollFiller), fillerEnumerator);

                List<PlayoutItem> playoutItems = _scheduler
                    .AddFiller(
                        startState,
                        enumerators,
                        scheduleItem,
                        new PlayoutItem
                        {
                            MediaItemId = 1,
                            Start = startState.CurrentTime.UtcDateTime,
                            Finish = startState.CurrentTime.AddHours(1).UtcDateTime
                        },
                        [],
                        new PlayoutBuildWarnings(),
                        new Random(SEED),
                        _cancellationToken);

                playoutItems.Count(pi => pi.MediaItemId != 1).ShouldBe(expectedFillerCount);
            }
        }

        [Test]
        public void Should_Schedule_Post_Roll_After_Padded_Mid_Roll()
        {
            // content 45 min, mid roll pad to 60, post roll 5 min
            // content + post = 50 min, mid roll will add two 5 min items
            // content + mid + post = 60 min

            Collection collectionOne = TwoItemCollection(1, 2, TimeSpan.FromMinutes(45));
            Collection collectionTwo = TwoItemCollection(3, 4, TimeSpan.FromMinutes(5));
            Collection collectionThree = TwoItemCollection(5, 6, TimeSpan.FromMinutes(5));

            var scheduleItem = new ProgramScheduleItemOne
            {
                Id = 1,
                Index = 1,
                Collection = collectionOne,
                CollectionId = collectionOne.Id,
                StartTime = null,
                PlaybackOrder = PlaybackOrder.Chronological,
                TailFiller = null,
                FallbackFiller = null,
                MidRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.MidRoll,
                    FillerMode = FillerMode.Pad,
                    PadToNearestMinute = 60,
                    CollectionId = 2,
                    Collection = collectionTwo
                },
                PostRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.PostRoll,
                    FillerMode = FillerMode.Count,
                    Count = 1,
                    CollectionId = 3,
                    Collection = collectionThree
                }
            };

            var scheduleItemsEnumerator = new OrderedScheduleItemsEnumerator(
                new List<ProgramScheduleItem> { scheduleItem },
                new CollectionEnumeratorState());

            var enumerator = new ChronologicalMediaCollectionEnumerator(
                collectionOne.MediaItems,
                new CollectionEnumeratorState());

            var midRollFillerEnumerator = new ChronologicalMediaCollectionEnumerator(
                collectionTwo.MediaItems,
                new CollectionEnumeratorState());

            var postRollFillerEnumerator = new ChronologicalMediaCollectionEnumerator(
                collectionThree.MediaItems,
                new CollectionEnumeratorState());

            PlayoutBuilderState startState = StartState(scheduleItemsEnumerator);

            Dictionary<CollectionKey, IMediaCollectionEnumerator> enumerators = CollectionEnumerators(
                scheduleItem,
                enumerator);

            enumerators.Add(CollectionKey.ForFillerPreset(scheduleItem.MidRollFiller), midRollFillerEnumerator);
            enumerators.Add(CollectionKey.ForFillerPreset(scheduleItem.PostRollFiller), postRollFillerEnumerator);

            List<PlayoutItem> playoutItems = _scheduler
                .AddFiller(
                    startState,
                    enumerators,
                    scheduleItem,
                    new PlayoutItem
                    {
                        MediaItemId = 1,
                        Start = startState.CurrentTime.UtcDateTime,
                        Finish = startState.CurrentTime.AddHours(1).UtcDateTime
                    },
                    new List<MediaChapter>
                    {
                        new() { StartTime = TimeSpan.Zero, EndTime = TimeSpan.FromMinutes(6) },
                        new() { StartTime = TimeSpan.FromMinutes(6), EndTime = TimeSpan.FromMinutes(45) }
                    },
                    new PlayoutBuildWarnings(),
                    new Random(),
                    _cancellationToken);

            playoutItems.Count.ShouldBe(5);

            // content chapter 1
            playoutItems[0].MediaItemId.ShouldBe(1);
            playoutItems[0].StartOffset.ShouldBe(startState.CurrentTime);

            // mid-roll 1
            playoutItems[1].MediaItemId.ShouldBe(3);
            playoutItems[1].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(6));

            // mid-roll 2
            playoutItems[2].MediaItemId.ShouldBe(4);
            playoutItems[2].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(11));

            // content chapter 2
            playoutItems[3].MediaItemId.ShouldBe(1);
            playoutItems[3].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(16));

            // post-roll
            playoutItems[4].MediaItemId.ShouldBe(5);
            playoutItems[4].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(55));
        }

        [Test]
        public void Should_Schedule_Post_Roll_After_Padded_Mid_Roll_With_Expression()
        {
            // content 45 min, mid roll pad to 60, post roll 5 min
            // content + post = 50 min, mid roll will add two 5 min items
            // content + mid + post = 60 min

            Collection collectionOne = TwoItemCollection(1, 2, TimeSpan.FromMinutes(45));
            Collection collectionTwo = TwoItemCollection(3, 4, TimeSpan.FromMinutes(5));
            Collection collectionThree = TwoItemCollection(5, 6, TimeSpan.FromMinutes(5));

            var scheduleItem = new ProgramScheduleItemOne
            {
                Id = 1,
                Index = 1,
                Collection = collectionOne,
                CollectionId = collectionOne.Id,
                StartTime = null,
                PlaybackOrder = PlaybackOrder.Chronological,
                TailFiller = null,
                FallbackFiller = null,
                MidRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.MidRoll,
                    FillerMode = FillerMode.Pad,
                    PadToNearestMinute = 60,
                    CollectionId = 2,
                    Collection = collectionTwo,
                    Expression = "point > (5 * 60) and total_progress < 0.5"
                },
                PostRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.PostRoll,
                    FillerMode = FillerMode.Count,
                    Count = 1,
                    CollectionId = 3,
                    Collection = collectionThree
                }
            };

            var scheduleItemsEnumerator = new OrderedScheduleItemsEnumerator(
                new List<ProgramScheduleItem> { scheduleItem },
                new CollectionEnumeratorState());

            var enumerator = new ChronologicalMediaCollectionEnumerator(
                collectionOne.MediaItems,
                new CollectionEnumeratorState());

            var midRollFillerEnumerator = new ChronologicalMediaCollectionEnumerator(
                collectionTwo.MediaItems,
                new CollectionEnumeratorState());

            var postRollFillerEnumerator = new ChronologicalMediaCollectionEnumerator(
                collectionThree.MediaItems,
                new CollectionEnumeratorState());

            PlayoutBuilderState startState = StartState(scheduleItemsEnumerator);

            Dictionary<CollectionKey, IMediaCollectionEnumerator> enumerators = CollectionEnumerators(
                scheduleItem,
                enumerator);

            enumerators.Add(CollectionKey.ForFillerPreset(scheduleItem.MidRollFiller), midRollFillerEnumerator);
            enumerators.Add(CollectionKey.ForFillerPreset(scheduleItem.PostRollFiller), postRollFillerEnumerator);

            List<PlayoutItem> playoutItems = _scheduler
                .AddFiller(
                    startState,
                    enumerators,
                    scheduleItem,
                    new PlayoutItem
                    {
                        MediaItemId = 1,
                        Start = startState.CurrentTime.UtcDateTime,
                        Finish = startState.CurrentTime.AddHours(1).UtcDateTime
                    },
                    [
                        new MediaChapter { StartTime = TimeSpan.Zero, EndTime = TimeSpan.FromMinutes(3) },
                        new MediaChapter { StartTime = TimeSpan.FromMinutes(3), EndTime = TimeSpan.FromMinutes(6) },
                        new MediaChapter { StartTime = TimeSpan.FromMinutes(6), EndTime = TimeSpan.FromMinutes(30) },
                        new MediaChapter { StartTime = TimeSpan.FromMinutes(30), EndTime = TimeSpan.FromMinutes(45) }
                    ],
                    new PlayoutBuildWarnings(),
                    new Random(),
                    _cancellationToken);

            playoutItems.Count.ShouldBe(5);

            // content chapter 1
            playoutItems[0].MediaItemId.ShouldBe(1);
            playoutItems[0].StartOffset.ShouldBe(startState.CurrentTime);

            // mid-roll 1
            playoutItems[1].MediaItemId.ShouldBe(3);
            playoutItems[1].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(6));

            // mid-roll 2
            playoutItems[2].MediaItemId.ShouldBe(4);
            playoutItems[2].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(11));

            // content chapter 2
            playoutItems[3].MediaItemId.ShouldBe(1);
            playoutItems[3].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(16));

            // post-roll
            playoutItems[4].MediaItemId.ShouldBe(5);
            playoutItems[4].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(55));
        }

        [Test]
        public void Should_Schedule_Post_Roll_After_Padded_Mid_Roll_With_Expression_Split()
        {
            // content 45 min, mid roll pad to 60, post roll 5 min
            // content + post = 50 min, mid roll will add two 5 min items
            // content + mid + post = 60 min

            Collection collectionOne = TwoItemCollection(1, 2, TimeSpan.FromMinutes(45));
            Collection collectionTwo = TwoItemCollection(3, 4, TimeSpan.FromMinutes(5));
            Collection collectionThree = TwoItemCollection(5, 6, TimeSpan.FromMinutes(5));

            var scheduleItem = new ProgramScheduleItemOne
            {
                Id = 1,
                Index = 1,
                Collection = collectionOne,
                CollectionId = collectionOne.Id,
                StartTime = null,
                PlaybackOrder = PlaybackOrder.Chronological,
                TailFiller = null,
                FallbackFiller = null,
                MidRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.MidRoll,
                    FillerMode = FillerMode.Pad,
                    PadToNearestMinute = 60,
                    CollectionId = 2,
                    Collection = collectionTwo,
                    Expression = "num % 2 == 0"
                },
                PostRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.PostRoll,
                    FillerMode = FillerMode.Count,
                    Count = 1,
                    CollectionId = 3,
                    Collection = collectionThree
                }
            };

            var scheduleItemsEnumerator = new OrderedScheduleItemsEnumerator(
                new List<ProgramScheduleItem> { scheduleItem },
                new CollectionEnumeratorState());

            var enumerator = new ChronologicalMediaCollectionEnumerator(
                collectionOne.MediaItems,
                new CollectionEnumeratorState());

            var midRollFillerEnumerator = new ChronologicalMediaCollectionEnumerator(
                collectionTwo.MediaItems,
                new CollectionEnumeratorState());

            var postRollFillerEnumerator = new ChronologicalMediaCollectionEnumerator(
                collectionThree.MediaItems,
                new CollectionEnumeratorState());

            PlayoutBuilderState startState = StartState(scheduleItemsEnumerator);

            Dictionary<CollectionKey, IMediaCollectionEnumerator> enumerators = CollectionEnumerators(
                scheduleItem,
                enumerator);

            enumerators.Add(CollectionKey.ForFillerPreset(scheduleItem.MidRollFiller), midRollFillerEnumerator);
            enumerators.Add(CollectionKey.ForFillerPreset(scheduleItem.PostRollFiller), postRollFillerEnumerator);

            List<PlayoutItem> playoutItems = _scheduler
                .AddFiller(
                    startState,
                    enumerators,
                    scheduleItem,
                    new PlayoutItem
                    {
                        MediaItemId = 1,
                        Start = startState.CurrentTime.UtcDateTime,
                        Finish = startState.CurrentTime.AddHours(1).UtcDateTime
                    },
                    [
                        new MediaChapter { StartTime = TimeSpan.Zero, EndTime = TimeSpan.FromMinutes(3) },
                        new MediaChapter { StartTime = TimeSpan.FromMinutes(3), EndTime = TimeSpan.FromMinutes(6) },
                        new MediaChapter { StartTime = TimeSpan.FromMinutes(6), EndTime = TimeSpan.FromMinutes(20) },
                        new MediaChapter { StartTime = TimeSpan.FromMinutes(20), EndTime = TimeSpan.FromMinutes(30) },
                        new MediaChapter { StartTime = TimeSpan.FromMinutes(30), EndTime = TimeSpan.FromMinutes(45) }
                    ],
                    new PlayoutBuildWarnings(),
                    new Random(),
                    _cancellationToken);

            playoutItems.Count.ShouldBe(6);

            // content chapter 1
            playoutItems[0].MediaItemId.ShouldBe(1);
            playoutItems[0].StartOffset.ShouldBe(startState.CurrentTime);

            // mid-roll 1
            playoutItems[1].MediaItemId.ShouldBe(3);
            playoutItems[1].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(6));

            // content chapter 2
            playoutItems[2].MediaItemId.ShouldBe(1);
            playoutItems[2].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(11));

            // mid-roll 2
            playoutItems[3].MediaItemId.ShouldBe(4);
            playoutItems[3].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(35));

            // content chapter 3
            playoutItems[4].MediaItemId.ShouldBe(1);
            playoutItems[4].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(40));

            // post-roll
            playoutItems[5].MediaItemId.ShouldBe(5);
            playoutItems[5].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(55));
        }

        [Test]
        public void Should_Schedule_Padded_Post_Roll_After_Mid_Roll_Count()
        {
            // content 45 min, mid roll 5 min, post roll pad to 60
            // content + mid = 50 min, post roll will add two 5 min items
            // content + mid + post = 60 min

            Collection collectionOne = TwoItemCollection(1, 2, TimeSpan.FromMinutes(45));
            Collection collectionTwo = TwoItemCollection(3, 4, TimeSpan.FromMinutes(5));
            Collection collectionThree = TwoItemCollection(5, 6, TimeSpan.FromMinutes(5));

            var scheduleItem = new ProgramScheduleItemOne
            {
                Id = 1,
                Index = 1,
                Collection = collectionOne,
                CollectionId = collectionOne.Id,
                StartTime = null,
                PlaybackOrder = PlaybackOrder.Chronological,
                TailFiller = null,
                FallbackFiller = null,
                MidRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.MidRoll,
                    FillerMode = FillerMode.Count,
                    Count = 1,
                    CollectionId = 2,
                    Collection = collectionTwo
                },
                PostRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.PostRoll,
                    FillerMode = FillerMode.Pad,
                    PadToNearestMinute = 60,
                    CollectionId = 3,
                    Collection = collectionThree
                }
            };

            var scheduleItemsEnumerator = new OrderedScheduleItemsEnumerator(
                new List<ProgramScheduleItem> { scheduleItem },
                new CollectionEnumeratorState());

            var enumerator = new ChronologicalMediaCollectionEnumerator(
                collectionOne.MediaItems,
                new CollectionEnumeratorState());

            var midRollFillerEnumerator = new ChronologicalMediaCollectionEnumerator(
                collectionTwo.MediaItems,
                new CollectionEnumeratorState());

            var postRollFillerEnumerator = new ChronologicalMediaCollectionEnumerator(
                collectionThree.MediaItems,
                new CollectionEnumeratorState());

            PlayoutBuilderState startState = StartState(scheduleItemsEnumerator);

            Dictionary<CollectionKey, IMediaCollectionEnumerator> enumerators = CollectionEnumerators(
                scheduleItem,
                enumerator);

            enumerators.Add(CollectionKey.ForFillerPreset(scheduleItem.MidRollFiller), midRollFillerEnumerator);
            enumerators.Add(CollectionKey.ForFillerPreset(scheduleItem.PostRollFiller), postRollFillerEnumerator);

            List<PlayoutItem> playoutItems = _scheduler
                .AddFiller(
                    startState,
                    enumerators,
                    scheduleItem,
                    new PlayoutItem
                    {
                        MediaItemId = 1,
                        Start = startState.CurrentTime.UtcDateTime,
                        Finish = startState.CurrentTime.AddHours(1).UtcDateTime
                    },
                    new List<MediaChapter>
                    {
                        new() { StartTime = TimeSpan.Zero, EndTime = TimeSpan.FromMinutes(6) },
                        new() { StartTime = TimeSpan.FromMinutes(6), EndTime = TimeSpan.FromMinutes(45) }
                    },
                    new PlayoutBuildWarnings(),
                    new Random(),
                    _cancellationToken);

            playoutItems.Count.ShouldBe(5);

            // content chapter 1
            playoutItems[0].MediaItemId.ShouldBe(1);
            playoutItems[0].StartOffset.ShouldBe(startState.CurrentTime);

            // mid-roll 1
            playoutItems[1].MediaItemId.ShouldBe(3);
            playoutItems[1].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(6));

            // content chapter 2
            playoutItems[2].MediaItemId.ShouldBe(1);
            playoutItems[2].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(11));

            // post-roll 1
            playoutItems[3].MediaItemId.ShouldBe(5);
            playoutItems[3].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(50));

            // post-roll 2
            playoutItems[4].MediaItemId.ShouldBe(6);
            playoutItems[4].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(55));
        }

        [Test]
        public void Should_Schedule_Padded_Post_Roll_After_Mid_Roll_Count_With_Expression()
        {
            // content 45 min, mid roll 5 min, post roll pad to 60
            // content + mid = 50 min, post roll will add two 5 min items
            // content + mid + post = 60 min

            Collection collectionOne = TwoItemCollection(1, 2, TimeSpan.FromMinutes(45));
            Collection collectionTwo = TwoItemCollection(3, 4, TimeSpan.FromMinutes(5));
            Collection collectionThree = TwoItemCollection(5, 6, TimeSpan.FromMinutes(5));

            var scheduleItem = new ProgramScheduleItemOne
            {
                Id = 1,
                Index = 1,
                Collection = collectionOne,
                CollectionId = collectionOne.Id,
                StartTime = null,
                PlaybackOrder = PlaybackOrder.Chronological,
                TailFiller = null,
                FallbackFiller = null,
                MidRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.MidRoll,
                    FillerMode = FillerMode.Count,
                    Count = 1,
                    CollectionId = 2,
                    Collection = collectionTwo,
                    Expression = "point > (5 * 60) and total_progress < 0.5"
                },
                PostRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.PostRoll,
                    FillerMode = FillerMode.Pad,
                    PadToNearestMinute = 60,
                    CollectionId = 3,
                    Collection = collectionThree
                }
            };

            var scheduleItemsEnumerator = new OrderedScheduleItemsEnumerator(
                new List<ProgramScheduleItem> { scheduleItem },
                new CollectionEnumeratorState());

            var enumerator = new ChronologicalMediaCollectionEnumerator(
                collectionOne.MediaItems,
                new CollectionEnumeratorState());

            var midRollFillerEnumerator = new ChronologicalMediaCollectionEnumerator(
                collectionTwo.MediaItems,
                new CollectionEnumeratorState());

            var postRollFillerEnumerator = new ChronologicalMediaCollectionEnumerator(
                collectionThree.MediaItems,
                new CollectionEnumeratorState());

            PlayoutBuilderState startState = StartState(scheduleItemsEnumerator);

            Dictionary<CollectionKey, IMediaCollectionEnumerator> enumerators = CollectionEnumerators(
                scheduleItem,
                enumerator);

            enumerators.Add(CollectionKey.ForFillerPreset(scheduleItem.MidRollFiller), midRollFillerEnumerator);
            enumerators.Add(CollectionKey.ForFillerPreset(scheduleItem.PostRollFiller), postRollFillerEnumerator);

            List<PlayoutItem> playoutItems = _scheduler
                .AddFiller(
                    startState,
                    enumerators,
                    scheduleItem,
                    new PlayoutItem
                    {
                        MediaItemId = 1,
                        Start = startState.CurrentTime.UtcDateTime,
                        Finish = startState.CurrentTime.AddHours(1).UtcDateTime
                    },
                    [
                        new MediaChapter { StartTime = TimeSpan.Zero, EndTime = TimeSpan.FromMinutes(3) },
                        new MediaChapter { StartTime = TimeSpan.FromMinutes(3), EndTime = TimeSpan.FromMinutes(6) },
                        new MediaChapter { StartTime = TimeSpan.FromMinutes(6), EndTime = TimeSpan.FromMinutes(30) },
                        new MediaChapter { StartTime = TimeSpan.FromMinutes(30), EndTime = TimeSpan.FromMinutes(45) }
                    ],
                    new PlayoutBuildWarnings(),
                    new Random(),
                    _cancellationToken);

            playoutItems.Count.ShouldBe(5);

            // content chapter 1
            playoutItems[0].MediaItemId.ShouldBe(1);
            playoutItems[0].StartOffset.ShouldBe(startState.CurrentTime);

            // mid-roll 1
            playoutItems[1].MediaItemId.ShouldBe(3);
            playoutItems[1].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(6));

            // content chapter 2
            playoutItems[2].MediaItemId.ShouldBe(1);
            playoutItems[2].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(11));

            // post-roll 1
            playoutItems[3].MediaItemId.ShouldBe(5);
            playoutItems[3].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(50));

            // post-roll 2
            playoutItems[4].MediaItemId.ShouldBe(6);
            playoutItems[4].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(55));
        }

        [Test]
        public void Should_Schedule_Break_Bumpers_Around_Mid_Roll_And_Before_Post_Roll()
        {
            Collection content = TwoItemCollection(1, 2, TimeSpan.FromHours(1));
            Collection midRoll = TwoItemCollection(3, 4, TimeSpan.FromMinutes(5));
            Collection postRoll = TwoItemCollection(5, 6, TimeSpan.FromMinutes(5));
            Collection intro = TwoItemCollection(7, 8, TimeSpan.FromMinutes(1));
            Collection outro = TwoItemCollection(9, 10, TimeSpan.FromMinutes(1));
            Collection postIntro = TwoItemCollection(11, 12, TimeSpan.FromMinutes(1));

            var scheduleItem = new ProgramScheduleItemOne
            {
                Id = 1,
                Index = 1,
                Collection = content,
                CollectionId = content.Id,
                StartTime = null,
                PlaybackOrder = PlaybackOrder.Chronological,
                MidRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.MidRoll, FillerMode = FillerMode.Count, Count = 1,
                    CollectionId = 3, Collection = midRoll
                },
                PostRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.PostRoll, FillerMode = FillerMode.Count, Count = 1,
                    CollectionId = 5, Collection = postRoll
                },
                MidRollIntroFiller = new FillerPreset
                {
                    FillerKind = FillerKind.MidRollIntro, FillerMode = FillerMode.Count, Count = 1,
                    CollectionId = 7, Collection = intro
                },
                MidRollOutroFiller = new FillerPreset
                {
                    FillerKind = FillerKind.MidRollOutro, FillerMode = FillerMode.Count, Count = 1,
                    CollectionId = 9, Collection = outro
                },
                PostRollIntroFiller = new FillerPreset
                {
                    FillerKind = FillerKind.PostRollIntro, FillerMode = FillerMode.Count, Count = 1,
                    CollectionId = 11, Collection = postIntro
                }
            };

            var scheduleItemsEnumerator = new OrderedScheduleItemsEnumerator(
                new List<ProgramScheduleItem> { scheduleItem },
                new CollectionEnumeratorState());

            PlayoutBuilderState startState = StartState(scheduleItemsEnumerator);

            Dictionary<CollectionKey, IMediaCollectionEnumerator> enumerators = CollectionEnumerators(
                scheduleItem,
                new ChronologicalMediaCollectionEnumerator(content.MediaItems, new CollectionEnumeratorState()));

            foreach ((FillerPreset preset, Collection collection) in new[]
                     {
                         (scheduleItem.MidRollFiller, midRoll),
                         (scheduleItem.PostRollFiller, postRoll),
                         (scheduleItem.MidRollIntroFiller, intro),
                         (scheduleItem.MidRollOutroFiller, outro),
                         (scheduleItem.PostRollIntroFiller, postIntro)
                     })
            {
                enumerators.Add(
                    CollectionKey.ForFillerPreset(preset),
                    new ChronologicalMediaCollectionEnumerator(collection.MediaItems, new CollectionEnumeratorState()));
            }

            List<PlayoutItem> playoutItems = _scheduler
                .AddFiller(
                    startState,
                    enumerators,
                    scheduleItem,
                    new PlayoutItem
                    {
                        MediaItemId = 1,
                        Start = startState.CurrentTime.UtcDateTime,
                        Finish = startState.CurrentTime.AddHours(1).UtcDateTime
                    },
                    new List<MediaChapter>
                    {
                        new() { StartTime = TimeSpan.Zero, EndTime = TimeSpan.FromMinutes(6) },
                        new() { StartTime = TimeSpan.FromMinutes(6), EndTime = TimeSpan.FromMinutes(60) }
                    },
                    new PlayoutBuildWarnings(),
                    new Random(),
                    _cancellationToken);

            playoutItems.Map(i => i.MediaItemId).ToList().ShouldBe([1, 7, 3, 9, 1, 11, 5]);
            playoutItems.Map(i => i.FillerKind).ToList().ShouldBe(
            [
                FillerKind.None, FillerKind.MidRollIntro, FillerKind.MidRoll, FillerKind.MidRollOutro,
                FillerKind.None, FillerKind.PostRollIntro, FillerKind.PostRoll
            ]);

            playoutItems[1].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(6));
            playoutItems[2].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(7));
            playoutItems[3].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(12));
            playoutItems[4].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(13));
            playoutItems[5].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(67));
            playoutItems[6].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(68));
        }

        [Test]
        public void Should_Count_Break_Bumpers_When_Padding_Mid_Roll()
        {
            // content 45 min + post-roll 5 + intro 2.5 + outro 2.5 = 55 min, so padding to 60 needs one 5 min item
            Collection content = TwoItemCollection(1, 2, TimeSpan.FromMinutes(45));
            Collection midRoll = TwoItemCollection(3, 4, TimeSpan.FromMinutes(5));
            Collection postRoll = TwoItemCollection(5, 6, TimeSpan.FromMinutes(5));
            Collection intro = TwoItemCollection(7, 8, TimeSpan.FromSeconds(150));
            Collection outro = TwoItemCollection(9, 10, TimeSpan.FromSeconds(150));

            var scheduleItem = new ProgramScheduleItemOne
            {
                Id = 1,
                Index = 1,
                Collection = content,
                CollectionId = content.Id,
                StartTime = null,
                PlaybackOrder = PlaybackOrder.Chronological,
                MidRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.MidRoll, FillerMode = FillerMode.Pad, PadToNearestMinute = 60,
                    CollectionId = 3, Collection = midRoll
                },
                PostRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.PostRoll, FillerMode = FillerMode.Count, Count = 1,
                    CollectionId = 5, Collection = postRoll
                },
                MidRollIntroFiller = new FillerPreset
                {
                    FillerKind = FillerKind.MidRollIntro, FillerMode = FillerMode.Count, Count = 1,
                    CollectionId = 7, Collection = intro
                },
                MidRollOutroFiller = new FillerPreset
                {
                    FillerKind = FillerKind.MidRollOutro, FillerMode = FillerMode.Count, Count = 1,
                    CollectionId = 9, Collection = outro
                }
            };

            var scheduleItemsEnumerator = new OrderedScheduleItemsEnumerator(
                new List<ProgramScheduleItem> { scheduleItem },
                new CollectionEnumeratorState());

            PlayoutBuilderState startState = StartState(scheduleItemsEnumerator);

            Dictionary<CollectionKey, IMediaCollectionEnumerator> enumerators = CollectionEnumerators(
                scheduleItem,
                new ChronologicalMediaCollectionEnumerator(content.MediaItems, new CollectionEnumeratorState()));

            foreach ((FillerPreset preset, Collection collection) in new[]
                     {
                         (scheduleItem.MidRollFiller, midRoll),
                         (scheduleItem.PostRollFiller, postRoll),
                         (scheduleItem.MidRollIntroFiller, intro),
                         (scheduleItem.MidRollOutroFiller, outro)
                     })
            {
                enumerators.Add(
                    CollectionKey.ForFillerPreset(preset),
                    new ChronologicalMediaCollectionEnumerator(collection.MediaItems, new CollectionEnumeratorState()));
            }

            List<PlayoutItem> playoutItems = _scheduler
                .AddFiller(
                    startState,
                    enumerators,
                    scheduleItem,
                    new PlayoutItem
                    {
                        MediaItemId = 1,
                        Start = startState.CurrentTime.UtcDateTime,
                        Finish = startState.CurrentTime.AddMinutes(45).UtcDateTime
                    },
                    new List<MediaChapter>
                    {
                        new() { StartTime = TimeSpan.Zero, EndTime = TimeSpan.FromMinutes(6) },
                        new() { StartTime = TimeSpan.FromMinutes(6), EndTime = TimeSpan.FromMinutes(45) }
                    },
                    new PlayoutBuildWarnings(),
                    new Random(),
                    _cancellationToken);

            playoutItems.Map(i => i.MediaItemId).ToList().ShouldBe([1, 7, 3, 9, 1, 5]);
            playoutItems[1].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(6));
            playoutItems[2].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromSeconds(510));
            playoutItems[3].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromSeconds(810));
            playoutItems[4].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(16));
            playoutItems[5].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(55));
            playoutItems[5].FinishOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(60));
        }

        [Test]
        public void Should_Schedule_Up_Next_Before_Post_Roll_With_Overlay()
        {
            Collection content = TwoItemCollection(1, 2, TimeSpan.FromMinutes(30));
            Collection postRoll = TwoItemCollection(5, 6, TimeSpan.FromMinutes(5));
            Collection postIntro = TwoItemCollection(11, 12, TimeSpan.FromMinutes(1));
            Collection next = TwoItemCollection(13, 14, TimeSpan.FromSeconds(20));

            var scheduleItem = new ProgramScheduleItemOne
            {
                Id = 1,
                Index = 1,
                Collection = content,
                CollectionId = content.Id,
                StartTime = null,
                PlaybackOrder = PlaybackOrder.Chronological,
                PostRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.PostRoll, FillerMode = FillerMode.Count, Count = 1,
                    CollectionId = 5, Collection = postRoll
                },
                PostRollIntroFiller = new FillerPreset
                {
                    FillerKind = FillerKind.PostRollIntro, FillerMode = FillerMode.Count, Count = 1,
                    CollectionId = 11, Collection = postIntro
                },
                NextFiller = new FillerPreset
                {
                    FillerKind = FillerKind.Next, FillerMode = FillerMode.Count, Count = 1,
                    CollectionId = 13, Collection = next, GraphicsElementId = 42
                }
            };

            var scheduleItemsEnumerator = new OrderedScheduleItemsEnumerator(
                new List<ProgramScheduleItem> { scheduleItem },
                new CollectionEnumeratorState());

            PlayoutBuilderState startState = StartState(scheduleItemsEnumerator);

            Dictionary<CollectionKey, IMediaCollectionEnumerator> enumerators = CollectionEnumerators(
                scheduleItem,
                new ChronologicalMediaCollectionEnumerator(content.MediaItems, new CollectionEnumeratorState()));

            foreach ((FillerPreset preset, Collection collection) in new[]
                     {
                         (scheduleItem.PostRollFiller, postRoll),
                         (scheduleItem.PostRollIntroFiller, postIntro),
                         (scheduleItem.NextFiller, next)
                     })
            {
                enumerators.Add(
                    CollectionKey.ForFillerPreset(preset),
                    new ChronologicalMediaCollectionEnumerator(collection.MediaItems, new CollectionEnumeratorState()));
            }

            List<PlayoutItem> playoutItems = _scheduler
                .AddFiller(
                    startState,
                    enumerators,
                    scheduleItem,
                    new PlayoutItem
                    {
                        MediaItemId = 1,
                        Start = startState.CurrentTime.UtcDateTime,
                        Finish = startState.CurrentTime.AddMinutes(30).UtcDateTime
                    },
                    new List<MediaChapter>(),
                    new PlayoutBuildWarnings(),
                    new Random(),
                    _cancellationToken);

            playoutItems.Map(i => i.MediaItemId).ToList().ShouldBe([1, 13, 11, 5]);
            playoutItems[1].FillerKind.ShouldBe(FillerKind.Next);
            playoutItems[1].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(30));
            playoutItems[1].PlayoutItemGraphicsElements.Count.ShouldBe(1);
            playoutItems[1].PlayoutItemGraphicsElements[0].GraphicsElementId.ShouldBe(42);
            playoutItems[2].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromSeconds(1820));
            playoutItems[3].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromSeconds(1880));
        }

        [Test]
        public void Should_Schedule_Multiple_Fallback_Items_For_Pad_Gap()
        {
            // content 45 min, post roll pad to 60 with an empty collection, remaining 15 min filled by 2 min fallback items
            // fallback has 2 min items, so 8 items will be scheduled.
            
            Collection collectionOne = TwoItemCollection(1, 2, TimeSpan.FromMinutes(45));
            Collection collectionTwo = new Collection { Id = 2, MediaItems = new List<MediaItem>() };
            Collection collectionThree = TwoItemCollection(5, 6, TimeSpan.FromMinutes(2));

            var scheduleItem = new ProgramScheduleItemOne
            {
                Id = 1,
                Index = 1,
                Collection = collectionOne,
                CollectionId = collectionOne.Id,
                StartTime = null,
                PlaybackOrder = PlaybackOrder.Chronological,
                TailFiller = null,
                FallbackFiller = new FillerPreset
                {
                    FillerKind = FillerKind.Fallback,
                    CollectionId = 3,
                    Collection = collectionThree
                },
                PostRollFiller = new FillerPreset
                {
                    FillerKind = FillerKind.PostRoll,
                    FillerMode = FillerMode.Pad,
                    PadToNearestMinute = 60,
                    CollectionId = 2,
                    Collection = collectionTwo
                }
            };

            var scheduleItemsEnumerator = new OrderedScheduleItemsEnumerator(
                new List<ProgramScheduleItem> { scheduleItem },
                new CollectionEnumeratorState());

            var enumerator = new ChronologicalMediaCollectionEnumerator(
                collectionOne.MediaItems,
                new CollectionEnumeratorState());

            var postRollFillerEnumerator = new ChronologicalMediaCollectionEnumerator(
                collectionTwo.MediaItems,
                new CollectionEnumeratorState());

            var fallbackFillerEnumerator = new ChronologicalMediaCollectionEnumerator(
                collectionThree.MediaItems,
                new CollectionEnumeratorState());

            PlayoutBuilderState startState = StartState(scheduleItemsEnumerator);

            Dictionary<CollectionKey, IMediaCollectionEnumerator> enumerators = CollectionEnumerators(
                scheduleItem,
                enumerator);

            enumerators.Add(CollectionKey.ForFillerPreset(scheduleItem.PostRollFiller), postRollFillerEnumerator);
            enumerators.Add(CollectionKey.ForFillerPreset(scheduleItem.FallbackFiller), fallbackFillerEnumerator);

            List<PlayoutItem> playoutItems = _scheduler
                .AddFiller(
                    startState,
                    enumerators,
                    scheduleItem,
                    new PlayoutItem
                    {
                        MediaItemId = 1,
                        Start = startState.CurrentTime.UtcDateTime,
                        Finish = startState.CurrentTime.AddMinutes(45).UtcDateTime
                    },
                    new List<MediaChapter>(),
                    new PlayoutBuildWarnings(),
                    new Random(),
                    _cancellationToken);

            playoutItems.Count.ShouldBe(9); // 1 primary + 8 fallback

            // primary
            playoutItems[0].MediaItemId.ShouldBe(1);
            playoutItems[0].StartOffset.ShouldBe(startState.CurrentTime);

            // fallback 1
            playoutItems[1].MediaItemId.ShouldBe(5);
            playoutItems[1].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(45));

            // fallback 8 (cut short)
            playoutItems[8].MediaItemId.ShouldBe(6);
            playoutItems[8].StartOffset.ShouldBe(startState.CurrentTime + TimeSpan.FromMinutes(59));
            (playoutItems[8].Finish - playoutItems[8].Start).ShouldBe(TimeSpan.FromMinutes(1));
            playoutItems[8].OutPoint.ShouldBe(TimeSpan.FromMinutes(1));
        }
    }

    [TestFixture]
    public class AddFallback : PlayoutModeSchedulerBaseTests
    {
        [Test]
        public void Should_Schedule_Multiple_Fallback_Items_For_Large_Gap()
        {
            Collection collectionOne = TwoItemCollection(1, 2, TimeSpan.FromMinutes(2));

            var scheduleItem = new ProgramScheduleItemOne
            {
                Id = 1,
                Index = 1,
                FallbackFiller = new FillerPreset
                {
                    FillerKind = FillerKind.Fallback,
                    CollectionId = 1,
                    Collection = collectionOne
                }
            };

            var scheduleItemsEnumerator = new OrderedScheduleItemsEnumerator(
                new List<ProgramScheduleItem> { scheduleItem },
                new CollectionEnumeratorState());

            var enumerator = new ChronologicalMediaCollectionEnumerator(
                collectionOne.MediaItems,
                new CollectionEnumeratorState());

            PlayoutBuilderState startState = StartState(scheduleItemsEnumerator);

            Dictionary<CollectionKey, IMediaCollectionEnumerator> enumerators = CollectionEnumerators(
                scheduleItem,
                enumerator);

            enumerators.Add(CollectionKey.ForFillerPreset(scheduleItem.FallbackFiller), enumerator);

            DateTimeOffset nextItemStart = startState.CurrentTime.AddMinutes(5);

            Tuple<PlayoutBuilderState, List<PlayoutItem>> result = ((TestScheduler)_scheduler).TestAddFallbackFiller(
                startState,
                enumerators,
                scheduleItem,
                new List<PlayoutItem>(),
                nextItemStart,
                _cancellationToken);

            List<PlayoutItem> playoutItems = result.Item2;

            playoutItems.Count.ShouldBe(3);

            playoutItems[0].MediaItemId.ShouldBe(1);
            playoutItems[0].StartOffset.ShouldBe(startState.CurrentTime);
            (playoutItems[0].Finish - playoutItems[0].Start).ShouldBe(TimeSpan.FromMinutes(2));

            playoutItems[1].MediaItemId.ShouldBe(2);
            playoutItems[1].StartOffset.ShouldBe(startState.CurrentTime.AddMinutes(2));
            (playoutItems[1].Finish - playoutItems[1].Start).ShouldBe(TimeSpan.FromMinutes(2));

            playoutItems[2].MediaItemId.ShouldBe(1);
            playoutItems[2].StartOffset.ShouldBe(startState.CurrentTime.AddMinutes(4));
            (playoutItems[2].Finish - playoutItems[2].Start).ShouldBe(TimeSpan.FromMinutes(1));
            playoutItems[2].OutPoint.ShouldBe(TimeSpan.FromMinutes(1));
        }
    }

    [TestFixture]
    public class GetStartTimeAfter
    {
        [Test]
        public void Should_Compare_Time_As_Local_Time()
        {
            IScheduleItemsEnumerator enumerator = Substitute.For<IScheduleItemsEnumerator>();

            var state = new PlayoutBuilderState(
                0,
                enumerator,
                None,
                None,
                false,
                false,
                0,
                DateTime.Today.AddHours(6).ToUniversalTime());

            var scheduleItem = new ProgramScheduleItemOne
            {
                StartTime = TimeSpan.FromHours(6)
            };

            DateTimeOffset result =
                PlayoutModeSchedulerBase<ProgramScheduleItem>.GetStartTimeAfter(
                    state,
                    scheduleItem,
                    Option<ILogger>.None);

            result.ShouldBe(DateTime.Today.AddHours(6));
        }
    }

    private static Movie TestMovie(int id, TimeSpan duration, DateTime aired) =>
        new()
        {
            Id = id,
            MovieMetadata = [new MovieMetadata { ReleaseDate = aired }],
            MediaVersions = [new MediaVersion { Duration = duration }]
        };


    private class TestScheduler()
        : PlayoutModeSchedulerBase<ProgramScheduleItem>(LoggerFactory.CreateLogger<TestScheduler>())
    {
        private static readonly ILoggerFactory LoggerFactory;

        static TestScheduler()
        {
            Log.Logger = new LoggerConfiguration()
                .MinimumLevel.Debug()
                .WriteTo.Console()
                .CreateLogger();

            LoggerFactory = new LoggerFactory().AddSerilog(Log.Logger);
        }

        public override PlayoutSchedulerResult Schedule(
            PlayoutBuilderState playoutBuilderState,
            Dictionary<CollectionKey, IMediaCollectionEnumerator> collectionEnumerators,
            ProgramScheduleItem scheduleItem,
            ProgramScheduleItem nextScheduleItem,
            DateTimeOffset hardStop,
            Random random,
            CancellationToken cancellationToken) =>
            throw new NotSupportedException();

        public Tuple<PlayoutBuilderState, List<PlayoutItem>> TestAddFallbackFiller(
            PlayoutBuilderState playoutBuilderState,
            Dictionary<CollectionKey, IMediaCollectionEnumerator> collectionEnumerators,
            ProgramScheduleItem scheduleItem,
            List<PlayoutItem> playoutItems,
            DateTimeOffset nextItemStart,
            CancellationToken cancellationToken) =>
            AddFallbackFiller(
                playoutBuilderState,
                collectionEnumerators,
                scheduleItem,
                playoutItems,
                nextItemStart,
                cancellationToken);

        protected override string SchedulingContextName => "Test";
    }
}

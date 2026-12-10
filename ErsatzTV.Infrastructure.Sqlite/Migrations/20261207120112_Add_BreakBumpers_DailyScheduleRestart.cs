using Microsoft.EntityFrameworkCore.Migrations;

#nullable disable

namespace ErsatzTV.Infrastructure.Sqlite.Migrations
{
    /// <inheritdoc />
    public partial class Add_BreakBumpers_DailyScheduleRestart : Migration
    {
        /// <inheritdoc />
        protected override void Up(MigrationBuilder migrationBuilder)
        {
            migrationBuilder.AddColumn<bool>(
                name: "RestartScheduleEachDay",
                table: "Playout",
                type: "INTEGER",
                nullable: false,
                defaultValue: false);

            migrationBuilder.AddColumn<int>(
                name: "GraphicsElementId",
                table: "FillerPreset",
                type: "INTEGER",
                nullable: true);

            migrationBuilder.CreateIndex(
                name: "IX_FillerPreset_GraphicsElementId",
                table: "FillerPreset",
                column: "GraphicsElementId");

            migrationBuilder.AddForeignKey(
                name: "FK_FillerPreset_GraphicsElement_GraphicsElementId",
                table: "FillerPreset",
                column: "GraphicsElementId",
                principalTable: "GraphicsElement",
                principalColumn: "Id",
                onDelete: ReferentialAction.SetNull);

            migrationBuilder.AddColumn<int>(
                name: "MidRollIntroFillerId",
                table: "ProgramScheduleItem",
                type: "INTEGER",
                nullable: true);

            migrationBuilder.AddColumn<int>(
                name: "MidRollOutroFillerId",
                table: "ProgramScheduleItem",
                type: "INTEGER",
                nullable: true);

            migrationBuilder.AddColumn<int>(
                name: "NextFillerId",
                table: "ProgramScheduleItem",
                type: "INTEGER",
                nullable: true);

            migrationBuilder.AddColumn<int>(
                name: "PostRollIntroFillerId",
                table: "ProgramScheduleItem",
                type: "INTEGER",
                nullable: true);

            migrationBuilder.CreateIndex(
                name: "IX_ProgramScheduleItem_MidRollIntroFillerId",
                table: "ProgramScheduleItem",
                column: "MidRollIntroFillerId");

            migrationBuilder.CreateIndex(
                name: "IX_ProgramScheduleItem_MidRollOutroFillerId",
                table: "ProgramScheduleItem",
                column: "MidRollOutroFillerId");

            migrationBuilder.CreateIndex(
                name: "IX_ProgramScheduleItem_NextFillerId",
                table: "ProgramScheduleItem",
                column: "NextFillerId");

            migrationBuilder.CreateIndex(
                name: "IX_ProgramScheduleItem_PostRollIntroFillerId",
                table: "ProgramScheduleItem",
                column: "PostRollIntroFillerId");

            migrationBuilder.AddForeignKey(
                name: "FK_ProgramScheduleItem_FillerPreset_MidRollIntroFillerId",
                table: "ProgramScheduleItem",
                column: "MidRollIntroFillerId",
                principalTable: "FillerPreset",
                principalColumn: "Id",
                onDelete: ReferentialAction.SetNull);

            migrationBuilder.AddForeignKey(
                name: "FK_ProgramScheduleItem_FillerPreset_MidRollOutroFillerId",
                table: "ProgramScheduleItem",
                column: "MidRollOutroFillerId",
                principalTable: "FillerPreset",
                principalColumn: "Id",
                onDelete: ReferentialAction.SetNull);

            migrationBuilder.AddForeignKey(
                name: "FK_ProgramScheduleItem_FillerPreset_NextFillerId",
                table: "ProgramScheduleItem",
                column: "NextFillerId",
                principalTable: "FillerPreset",
                principalColumn: "Id",
                onDelete: ReferentialAction.SetNull);

            migrationBuilder.AddForeignKey(
                name: "FK_ProgramScheduleItem_FillerPreset_PostRollIntroFillerId",
                table: "ProgramScheduleItem",
                column: "PostRollIntroFillerId",
                principalTable: "FillerPreset",
                principalColumn: "Id",
                onDelete: ReferentialAction.SetNull);
        }

        /// <inheritdoc />
        protected override void Down(MigrationBuilder migrationBuilder)
        {
            migrationBuilder.DropForeignKey(
                name: "FK_ProgramScheduleItem_FillerPreset_MidRollIntroFillerId",
                table: "ProgramScheduleItem");

            migrationBuilder.DropForeignKey(
                name: "FK_ProgramScheduleItem_FillerPreset_MidRollOutroFillerId",
                table: "ProgramScheduleItem");

            migrationBuilder.DropForeignKey(
                name: "FK_ProgramScheduleItem_FillerPreset_NextFillerId",
                table: "ProgramScheduleItem");

            migrationBuilder.DropForeignKey(
                name: "FK_ProgramScheduleItem_FillerPreset_PostRollIntroFillerId",
                table: "ProgramScheduleItem");

            migrationBuilder.DropIndex(
                name: "IX_ProgramScheduleItem_MidRollIntroFillerId",
                table: "ProgramScheduleItem");

            migrationBuilder.DropIndex(
                name: "IX_ProgramScheduleItem_MidRollOutroFillerId",
                table: "ProgramScheduleItem");

            migrationBuilder.DropIndex(
                name: "IX_ProgramScheduleItem_NextFillerId",
                table: "ProgramScheduleItem");

            migrationBuilder.DropIndex(
                name: "IX_ProgramScheduleItem_PostRollIntroFillerId",
                table: "ProgramScheduleItem");

            migrationBuilder.DropColumn(
                name: "MidRollIntroFillerId",
                table: "ProgramScheduleItem");

            migrationBuilder.DropColumn(
                name: "MidRollOutroFillerId",
                table: "ProgramScheduleItem");

            migrationBuilder.DropColumn(
                name: "NextFillerId",
                table: "ProgramScheduleItem");

            migrationBuilder.DropColumn(
                name: "PostRollIntroFillerId",
                table: "ProgramScheduleItem");

            migrationBuilder.DropForeignKey(
                name: "FK_FillerPreset_GraphicsElement_GraphicsElementId",
                table: "FillerPreset");

            migrationBuilder.DropIndex(
                name: "IX_FillerPreset_GraphicsElementId",
                table: "FillerPreset");

            migrationBuilder.DropColumn(
                name: "GraphicsElementId",
                table: "FillerPreset");

            migrationBuilder.DropColumn(
                name: "RestartScheduleEachDay",
                table: "Playout");
        }
    }
}
